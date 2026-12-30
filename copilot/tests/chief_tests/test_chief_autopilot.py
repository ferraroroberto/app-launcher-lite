"""Tests for `chief_ops.py autopilot` and the per-repo dispatch hold (stdlib unittest).

Run:  python -m unittest discover -s tests -v

The pass runs against a scratch state dir and the loopback launcher stub of
`test_chief_lanes.py`; GitLab and the checkout are injected through `Facts`.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills" / "_lib"))
sys.path.append(str(Path(__file__).resolve().parent.parent))

import chief_managed  # noqa: E402
import chief_plan  # noqa: E402
from test_chief_lanes import StubbedLauncherCase, _board, _card, _ops  # noqa: E402

from chief import autopilot, launcher, lite_lanes, repo_hold  # noqa: E402

REPORT = "MERGE=merged\nPRIMARY=live\nOWNER_CHECK=none\nThe merge request is merged."


class ReportGapTests(unittest.TestCase):
    def _gap(self, text: str):
        return autopilot.report_gap({"excerpt": text})

    def test_a_clean_report_has_no_gap(self) -> None:
        self.assertIsNone(self._gap(REPORT))
        self.assertIsNone(self._gap("VISUAL_PROOF=n/a\n" + REPORT + "\nNothing for you to verify."))

    def test_anything_short_of_clean_stays_with_the_chief(self) -> None:
        for text, why in (
            ("", "no report excerpt"),
            ("Waiting for the gate to finish.", "report names no finish line"),
            ("MERGE=queued\nmerged soon", "MERGE=queued"),
            (REPORT + "\nPRIMARY=stale reason=dirty", "PRIMARY=stale"),
            (REPORT.replace("OWNER_CHECK=none", "OWNER_CHECK=unknown"), "OWNER_CHECK=unknown"),
            (REPORT + "\nVISUAL_PROOF=missing", "VISUAL_PROOF=missing"),
            (REPORT + "\nPlease restart the service.", "hands a step to the owner (please restart)"),
            (REPORT + "\nNothing for you to verify except the icon, which you'll need to open.",
             "hands a step to the owner (for you to)"),
            (REPORT + "\nShall I also tidy the docs?", "asks a question"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self._gap(text), why)


class AutopilotCase(StubbedLauncherCase):
    """One chief-managed lane `lane-1` on demo#7, its plan row building, one turn-end event."""

    def setUp(self) -> None:
        super().setUp()
        repos = self.state / "repos"
        repos.mkdir()
        patched = mock.patch.object(launcher, "REPOS_ROOT", repos)
        patched.start()
        self.addCleanup(patched.stop)
        self.inbox = self.state / "chief-inbox"
        self.inbox.mkdir()
        self.plan = self.state / "chief-plan.json"
        chief_managed.mark("lane-1", "demo", 7, dispatch_id="d1")
        chief_plan.update(self.plan, lambda doc: chief_plan.add_item(doc, "demo#7", "Do the thing", "building"))
        self.stub.routes["/api/board"] = _board(_card("lane-1", "demo"))
        self.stub.routes["/api/claude-code/sessions/lane-1/stop"] = (200, {"ok": True})
        self.stub.routes["/api/board/chief/settings"] = (200, {"settings": {"auto_drain": False}})

    def _event(self, event_id: str = "e1", **fields) -> Path:
        event = {"kind": "turn-end", "launcher_sid": "lane-1", "repo": "demo", "number": 7,
                 "dispatch_id": "d1", "busy": False, "excerpt": REPORT, **fields}
        path = self.inbox / f"{int(time.time() * 1000)}-{event_id}.json"
        path.write_text(json.dumps(event), encoding="utf-8")
        return path

    def _facts(self, **over) -> autopilot.Facts:
        reads = {"issue": lambda *_: {"state": "CLOSED", "labels": [], "mrs": [("demo", 3)]},
                 "mr_merged": lambda *_: True, "verify": lambda _repo: ("CLEAN", "")}
        return autopilot.Facts(**{**reads, **over})

    def _run(self, facts: autopilot.Facts, dry_run: bool = False) -> tuple:
        args = argparse.Namespace(dry_run=dry_run, plan_file=str(self.plan), inbox=str(self.inbox),
                                  base_url=self.stub.url)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = autopilot.cmd_autopilot(args, facts)
        return code, out.getvalue()

    def _row_status(self) -> str:
        return chief_plan.all_rows(chief_plan.load(self.plan))[0]["status"]

    def _journal(self) -> list:
        path = self.state / "chief-journal.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [(row["kind"], row["text"]) for row in rows if row.get("actor") == "autopilot"]


class CloseOutTests(AutopilotCase):
    def test_a_finished_lane_is_stopped_marked_merged_swept_and_acked(self) -> None:
        self._event()
        code, out = self._run(self._facts())
        self.assertEqual(code, 0, out)
        self.assertIn("action=closed", out)
        self.assertIn("AUTOPILOT=done closed=1 left=0 unknown=0", out)
        self.assertEqual([path for path, _ in self.stub.posts], ["/api/claude-code/sessions/lane-1/stop"])
        self.assertEqual(self._row_status(), "merged")
        self.assertEqual(list(self.inbox.glob("*.json")) + list((self.inbox / ".claimed").glob("*.json")), [])
        self.assertEqual([kind for kind, _ in self._journal()], ["merged", "note"])

    def test_dry_run_only_journals_and_leaves_the_event_for_a_real_pass(self) -> None:
        event = self._event()
        code, out = self._run(self._facts(), dry_run=True)
        self.assertEqual(code, 0, out)
        self.assertIn("action=would-close", out)
        self.assertEqual((self.stub.posts, self._row_status(), event.exists()), ([], "building", True))
        self.assertEqual(self._journal(), [("note", "would: close out demo#7: merged and verified")])
        self.assertIn("action=closed", self._run(self._facts())[1])

    def test_what_is_not_finished_or_not_read_is_left_unclaimed(self) -> None:
        for name, fields, over, action in (
            ("busy", {"busy": True}, {}, "left"),
            ("open", {}, {"issue": lambda *_: {"state": "OPEN"}}, "left"),
            ("labelled", {}, {"issue": lambda *_: {"state": "CLOSED", "labels": ["needs-owner"], "mrs": []}}, "left"),
            ("unmerged", {}, {"mr_merged": lambda *_: False}, "left"),
            ("unread", {}, {"mr_merged": lambda *_: None}, "unknown"),
            ("dirty", {}, {"verify": lambda _repo: ("DIRTY", "uncommitted changes")}, "left"),
        ):
            with self.subTest(name):
                event = self._event(name, **fields)
                code, out = self._run(self._facts(**over))
                self.assertIn(f"id={name} ref=demo#7 action={action} ", out)
                self.assertEqual(code, 1 if action == "unknown" else 0, out)
                self.assertTrue(event.exists())
                event.unlink()
        self.assertEqual((self.stub.posts, self._row_status()), ([], "building"))

    def test_a_failed_step_puts_the_event_back_for_the_chief(self) -> None:
        event = self._event()
        self.stub.routes["/api/claude-code/sessions/lane-1/stop"] = (500, {"detail": "no"})
        code, out = self._run(self._facts())
        self.assertEqual(code, 1, out)
        self.assertIn("action=unknown reason=stop not confirmed", out)
        self.assertTrue(event.exists())
        self.assertEqual(self._row_status(), "building")

    def test_inbox_judges_before_it_claims_only_with_the_switch_on(self) -> None:
        faked = self._facts()
        facts = mock.patch.object(autopilot, "Facts", lambda: faked)
        facts.start()
        self.addCleanup(facts.stop)
        plan = mock.patch.object(chief_plan, "plan_file", lambda: self.plan)
        plan.start()
        self.addCleanup(plan.stop)
        for mode, expected, status in (("off", "INBOX=events n=1", "building"),
                                       ("on", "INBOX=empty", "merged")):
            with self.subTest(mode):
                self.stub.routes["/api/config"] = (200, {"chief_autopilot": mode})
                self._event(mode)
                out = _ops("inbox", "--base-url", self.stub.url)[1]
                self.assertIn(expected, out)
                self.assertEqual(self._row_status(), status)
                for left in (self.inbox / ".claimed").glob("*.json"):
                    left.unlink()


class UnconfirmedRecoveryTests(AutopilotCase):
    def test_a_lane_that_surfaces_is_marked_and_never_dispatched_again(self) -> None:
        self.stub.routes["/api/board"] = _board(_card("late", "other"))
        args = argparse.Namespace(base_url=self.stub.url)
        line = autopilot.recover_unconfirmed(
            args, "DRAIN_STOPPED=other#2 reason=unconfirmed\n", self.plan, self._facts())
        self.assertIn("AUTOPILOT_RECOVERED=other#2 session=late", line)
        self.assertEqual(chief_managed.read_rows(chief_managed.state_file())["late"]["number"], 2)
        self.assertEqual(self.stub.posts, [])


class RepoHoldTests(StubbedLauncherCase):
    """Two dispatch paths on one repo: the second must not start a lane the Board does not list yet."""

    def setUp(self) -> None:
        super().setUp()
        self.stub.routes["/api/board/chief/skills"] = (200, {"ready": True, "source": "bundled"})
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})

    def test_a_second_dispatch_skips_a_repo_whose_lane_is_not_listed_yet(self) -> None:
        self.assertIsNone(repo_hold.take("demo", "demo#7", "first"))
        reason = repo_hold.take("Demo", "demo#8", "second")
        self.assertTrue(repo_hold.is_busy_refusal(reason or ""), reason)
        code, out = _ops("dispatch", "demo", "8", "--base-url", self.stub.url)
        self.assertEqual(code, 1, out)
        self.assertIn(repo_hold.SKIP_LINE, out)
        self.assertEqual(self.stub.posts, [])

    def test_an_unlisted_lane_stays_held_and_a_refused_start_does_not(self) -> None:
        spawn = repo_hold.Spawn(possible=True, sid="lane-9")
        self.assertIsNone(repo_hold.take("demo", "demo#7", "t"))
        with mock.patch.object(repo_hold, "LIST_WAIT_SECONDS", 0.0), contextlib.redirect_stdout(io.StringIO()):
            repo_hold.settle("demo", "demo#7", "t", spawn, lambda _sid: None)
        self.assertIn("session lane-9", repo_hold.take("demo", "demo#8", "u") or "")
        self.assertIsNone(repo_hold.take("tools", "tools#1", "v"))
        repo_hold.settle("tools", "tools#1", "v", repo_hold.Spawn(), lite_lanes._board_lists)
        self.assertIsNone(repo_hold.take("tools", "tools#1", "w"))

    def test_an_unreadable_hold_file_refuses(self) -> None:
        (self.state / repo_hold.HOLD_FILENAME).write_text("not json", encoding="utf-8")
        self.assertIn("repo dispatch hold not confirmed", repo_hold.take("demo", "demo#7", "t") or "")


if __name__ == "__main__":
    unittest.main()
