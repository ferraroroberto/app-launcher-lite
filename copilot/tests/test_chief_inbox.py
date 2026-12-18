"""Tests for the lite chief mailbox: hooks/chief_inbox.py and chief_ops inbox/ack.

Run:  python -m unittest discover -s tests -v

Hermetic: every case points COPILOT_HOOKS_STATE_DIR at a temp folder. The
contract is fleet-config's docs/chief-mailbox.md v2; the ported reader
(skills/_lib/chief/mailbox.py) claiming what the lite writer published is the
cross-check.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "hooks"))
sys.path.insert(0, str(REPO / "skills" / "_lib"))

import chief_inbox  # noqa: E402
import chief_managed  # noqa: E402
import chief_ops  # noqa: E402

from chief import lite_lanes  # noqa: E402


def _ops(*argv: str) -> tuple:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = chief_ops.main(list(argv))
    return code, out.getvalue()


class MailboxTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.state = Path(self._td.name)
        self.inbox = self.state / "chief-inbox"
        self.transcript = self.state / "events.jsonl"
        self.transcript.write_text(
            json.dumps({"type": "assistant.message", "data": {"content": "first"}}) + "\n"
            + json.dumps({"type": "assistant.message", "data": {"content": "Gate PASS, PR open."}}) + "\n"
            + json.dumps({"type": "assistant.turn_end", "data": {}}) + "\n",
            encoding="utf-8")
        env = {"COPILOT_HOOKS_STATE_DIR": str(self.state), "APP_LAUNCHER_SESSION_ID": "sid-1",
               "APP_LAUNCHER_AGENT": "copilot"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        # `inbox` adds the chief's compact-due line from a launcher read; keep it off the network.
        due = mock.patch("chief.lite_compact.chief_compact_status", return_value=(None, "COMPACT_OFF"))
        due.start()
        self.addCleanup(due.stop)

    def _events(self) -> list:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.inbox.glob("*.json"))]

    def test_unmanaged_and_non_launcher_sessions_write_nothing(self) -> None:
        self.assertIsNone(chief_inbox.record({}, "agentStop"))  # no registry at all
        chief_managed.mark("other-sid", "fleet-config-lite", 1)
        self.assertIsNone(chief_inbox.record({}, "agentStop"))
        with mock.patch.dict(os.environ, {"APP_LAUNCHER_SESSION_ID": ""}):
            self.assertIsNone(chief_inbox.record({}, "agentStop"))
        self.assertFalse(self.inbox.exists())

    def test_undetermined_registry_writes_nothing(self) -> None:
        (self.state / "chief-managed.json").write_text("{not json", encoding="utf-8")
        row, reason = chief_inbox.managed_row("sid-1")
        self.assertEqual((row, reason), (None, chief_inbox.UNDETERMINED))
        self.assertIsNone(chief_inbox.record({}, "agentStop"))

    def test_turn_end_event_matches_the_v2_schema(self) -> None:
        chief_managed.mark("sid-1", "fleet-config-lite", 102, dispatch_id="d" * 32)
        path = chief_inbox.record({"transcript_path": str(self.transcript)}, "agentStop")
        event = json.loads(path.read_text(encoding="utf-8"))
        self.assertRegex(path.name, r"^\d+-[0-9a-f]{32}\.json$")
        self.assertEqual(path.name.split("-", 1)[1], event["id"] + ".json")
        self.assertEqual({k: event[k] for k in ("v", "kind", "event", "launcher_sid", "repo", "number",
                                                 "agent", "dispatch_id", "excerpt", "excerpt_source")},
                         {"v": 2, "kind": "turn-end", "event": "Stop", "launcher_sid": "sid-1",
                          "repo": "fleet-config-lite", "number": 102, "agent": "copilot",
                          "dispatch_id": "d" * 32, "excerpt": "Gate PASS, PR open.",
                          "excerpt_source": "transcript"})
        self.assertNotIn("excerpt_unavailable", event)
        self.assertRegex(event["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def _recorded_lane(self, *extra: dict, drop_last: int = 0) -> Path:
        """The live lane recording (a background sleep still running at its turn end), plus ``extra``."""
        fixture = REPO.parent / "tests" / "fixtures" / "copilot_turn_background.jsonl"
        lines = fixture.read_text(encoding="utf-8").splitlines()
        lines = lines[:len(lines) - drop_last] + [json.dumps(e) for e in extra]
        path = self.state / "lane.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_a_turn_end_with_background_work_running_is_busy(self) -> None:
        chief_managed.mark("sid-1", "fleet-config-lite", 102)
        event = json.loads(chief_inbox.record({"transcript_path": str(self._recorded_lane())},
                                              "agentStop").read_text(encoding="utf-8"))
        self.assertEqual((event["kind"], event["busy"], event["excerpt"]),
                         ("turn-end", True, "started background sleep"))

    def test_a_clean_turn_end_is_not_busy_and_an_unread_one_says_nothing(self) -> None:
        chief_managed.mark("sid-1", "fleet-config-lite", 102)
        done = {"type": "system.notification", "data": {"kind": {"type": "shell_completed", "shellId": "0"}}}
        event = json.loads(chief_inbox.record({"transcript_path": str(self._recorded_lane(done))},
                                              "agentStop").read_text(encoding="utf-8"))
        self.assertIs(event["busy"], False)
        with mock.patch.object(chief_inbox, "TURN_READER", self.state / "missing.py"):
            self.assertEqual(chief_inbox.turn_end_state(str(self.transcript)), ("turn-end", {}))

    def test_a_turn_that_wrote_no_reply_is_published_as_turn_failed(self) -> None:
        chief_managed.mark("sid-1", "fleet-config-lite", 102)
        failed = self._recorded_lane(
            {"type": "assistant.turn_start", "data": {}},
            {"type": "session.error", "data": {"message": "No response was returned. Send your message again"}},
            {"type": "assistant.turn_end", "data": {}, "timestamp": "2026-11-23T20:44:58.100Z"},
            drop_last=4)
        path = chief_inbox.record({"transcript_path": str(failed)}, "agentStop")
        event = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((event["kind"], event["event"]), ("turn-failed", "Stop"))
        self.assertTrue(event["error"].startswith("No response was returned"))
        self.assertNotIn("busy", event)
        # One turn end, one event: a failed turn shares the turn-end debounce and stamp.
        self.assertIsNone(chief_inbox.record({"transcript_path": str(failed)}, "agentStop"))
        self.assertTrue(chief_inbox.stamp_path(self.inbox, "turn-end", "sid-1").exists())
        code, out = _ops("inbox")
        self.assertIn("kind=turn-failed", out)

    def test_second_turn_end_is_debounced_but_session_end_is_not(self) -> None:
        chief_managed.mark("sid-1", "fleet-config-lite", 102)
        self.assertIsNotNone(chief_inbox.record({}, "agentStop"))
        self.assertIsNone(chief_inbox.record({}, "agentStop"))
        end = json.loads(chief_inbox.record({}, "sessionEnd").read_text(encoding="utf-8"))
        self.assertEqual((end["kind"], end["event"], end["excerpt"]), ("session-end", "SessionEnd", None))
        self.assertIn("excerpt_unavailable", end)
        first = self._events()[0]
        self.assertEqual(first["excerpt_unavailable"], "no transcriptPath in the payload")

    def test_inbox_claims_and_ack_retires(self) -> None:
        chief_managed.mark("sid-1", "fleet-config-lite", 102)
        chief_inbox.record({"transcript_path": str(self.transcript)}, "agentStop")
        chief_inbox.record({}, "sessionEnd")
        self.assertEqual(_ops("inbox", "--count"), (0, "PENDING=2\n"))
        code, out = _ops("inbox")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("INBOX=events n=2"))
        self.assertIn("Gate PASS, PR open.", out)
        ids = [e["id"] for e in self._claimed()]
        self.assertEqual(_ops("ack", *ids), (0, "ACKED=2\n"))
        self.assertEqual(_ops("inbox")[1].strip(), "INBOX=empty")
        self.assertEqual(_ops("ack", "nope"), (1, "ACKED=0\nACK_MISSING=nope\n"))

    def test_decisions_log_records_mark_write_skip_claim_and_ack(self) -> None:
        chief_managed.mark("sid-1", "fleet-config-lite", 102, dispatch_id="d" * 32)
        lite_lanes.note_lane_mark("sid-1", "fleet-config-lite", 102, "d" * 32)
        written = chief_inbox.record({}, "agentStop")
        chief_inbox.record({}, "agentStop")  # debounced
        _ops("inbox")
        ids = [e["id"] for e in self._claimed()]
        _ops("ack", *ids, "nope")
        lines = (self.state / "chief-decisions.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 5)
        for line in lines:
            self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} \[INFO\] (mailbox|lane-mark): ")
        self.assertIn("lane-mark: marked sid-1 chief-managed for fleet-config-lite#102 dispatch=" + "d" * 32,
                      lines[0])
        self.assertIn(f"mailbox: event written {written.name} kind=turn-end lane=sid-1", lines[1])
        self.assertRegex(lines[2], r"mailbox: turn-end for sid-1: skipped, within 45s of the last \(\d+s\)$")
        self.assertIn(f"mailbox: claimed 1 [{ids[0]}] reoffered 0 [] dropped 0", lines[3])
        self.assertIn(f"mailbox: acked 1 [{ids[0]}] missing 1 [nope]", lines[4])

    def _claimed(self) -> list:
        return [json.loads(p.read_text(encoding="utf-8")) for p in (self.inbox / ".claimed").glob("*.json")]

    def test_session_state_hook_publishes_through_the_real_entry_point(self) -> None:
        chief_managed.mark("sid-1", "fleet-config-lite", 102)
        payload = json.dumps({"sessionId": "c1", "cwd": str(self.state),
                              "transcriptPath": str(self.transcript), "stopReason": "end_turn"})
        proc = subprocess.run([sys.executable, str(REPO / "hooks" / "session_state.py"), "agentStop"],
                              input=payload, capture_output=True, text=True, timeout=30,
                              env={**os.environ, "PYTHONUTF8": "1"},
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(proc.returncode, 0)
        events = self._events()
        self.assertEqual([(e["kind"], e["excerpt"]) for e in events], [("turn-end", "Gate PASS, PR open.")])
        rows = json.loads((self.state / "sessions-state.json").read_text(encoding="utf-8"))
        self.assertEqual(rows["c1"]["status"], "needs-you")


class FallbackWakeLineTest(unittest.TestCase):
    """`wake`'s second line names the launcher's fallback wake, unknown when unread."""

    def test_line_per_setting(self):
        from chief import lite_lanes
        cases = [({"chief_fallback_minutes": 30}, "FALLBACK_WAKE=on minutes=30"),
                 ({"chief_fallback_minutes": 0}, "FALLBACK_WAKE=off"),
                 ({"chief_fallback_minutes": True}, "FALLBACK_WAKE=unknown"),
                 ({}, "FALLBACK_WAKE=unknown"), (None, "FALLBACK_WAKE=unknown")]
        for config, line in cases:
            self.assertEqual(lite_lanes.fallback_wake_line(config), line)


class ReofferSettingTest(unittest.TestCase):
    """`inbox` re-offers a stale claim after Lite's `chief_reoffer_minutes`, the window the
    launcher's doorbell counts by, and after the mailbox default when that is unread."""

    def test_reoffer_seconds_per_setting(self):
        from chief import lite_commands, mailbox
        with tempfile.TemporaryDirectory() as td:
            config = Path(td) / "webapp_config.json"
            self.assertEqual(lite_commands.reoffer_seconds(config), mailbox.CLAIM_STALE_SECONDS)
            self.assertEqual(mailbox.CLAIM_STALE_SECONDS, 900.0)
            config.write_text(json.dumps({"chief_reoffer_minutes": 30}), encoding="utf-8")
            self.assertEqual(lite_commands.reoffer_seconds(config), 1800.0)
            for junk in (0, -1, True, "30", None):
                config.write_text(json.dumps({"chief_reoffer_minutes": junk}), encoding="utf-8")
                self.assertEqual(lite_commands.reoffer_seconds(config), 900.0)
            config.write_text("{not json", encoding="utf-8")
            self.assertEqual(lite_commands.reoffer_seconds(config), 900.0)


class JobSilentRenderTest(unittest.TestCase):
    """A `job-silent` event reads as a quiet run still going, never as a failure or a lane."""

    def test_the_event_renders_by_name_with_its_quiet_time(self):
        from chief import mailbox
        event = {"kind": "job-silent", "job_name": "Snapshot", "quiet_seconds": 1800,
                 "bound_seconds": 3600, "run_id": "r1", "repo": None, "job_id": "snap",
                 "trigger": "schedule", "script_path": "s.py"}
        head, detail = mailbox._kind_lines(event)
        self.assertEqual(head, "- job Snapshot quiet quiet_seconds=1800 run=r1 repo=-")
        self.assertIn("bound_seconds=3600", detail)
        self.assertEqual(mailbox.EVENT_KIND_TEXT["job-silent"], "job silent")


if __name__ == "__main__":
    unittest.main()
