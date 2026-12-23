"""A lane parked on a merge status that was still settling: the whole sequence, without a forge.

A chief-managed lane ends a turn blocked on a `checking` merge request, is told to retry, ends
a second turn, and then nothing wakes anyone when the status turns `mergeable`. The real hook
and the real mailbox verbs write the logs; the launcher's lane wake trail must name the cause
from them, and the real merge verb must wait the status out instead of parking.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "hooks"))
sys.path.insert(0, str(REPO / "skills" / "_lib"))
sys.path.append(str(REPO.parent))

import chief_inbox  # noqa: E402
import chief_managed  # noqa: E402
import chief_ops  # noqa: E402

from chief import lite_merge  # noqa: E402
from src.chief.lanes import wake_trail  # noqa: E402

SID = "sid-parked"


class ParkedLaneTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.inbox = self.state / "chief-inbox"
        for name in (wake_trail.EVENTS_LOG_NAME, wake_trail.DOORBELL_LOG_NAME):
            (self.state / name).write_text("", encoding="utf-8")
        self.transcript = self.state / "events.jsonl"
        for patcher in (
            mock.patch.dict(os.environ, {"COPILOT_HOOKS_STATE_DIR": str(self.state),
                                         "APP_LAUNCHER_SESSION_ID": SID, "APP_LAUNCHER_AGENT": "copilot"}),
            mock.patch("chief.lite_compact.chief_compact_status", return_value=(None, "COMPACT_OFF")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        chief_managed.mark(SID, "demo", 12)

    def end_turn(self, reply: str) -> None:
        self.transcript.write_text(
            json.dumps({"type": "assistant.message", "data": {"content": reply}}) + "\n"
            + json.dumps({"type": "assistant.turn_end", "data": {}}) + "\n", encoding="utf-8")
        chief_inbox.record({"transcript_path": str(self.transcript)}, "agentStop")

    def chief_handles_its_mailbox(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            chief_ops.main(["inbox"])
            chief_ops.main(["ack", *(p.stem.split("-", 1)[1] for p in (self.inbox / ".claimed").glob("*.json"))])

    def lane_an_hour_later(self) -> dict:
        trail = wake_trail.build(inbox=self.inbox, registry=self.state / "chief-managed.json", log_dir=self.state,
                                 minutes=180,
                                 now=datetime.now() + timedelta(hours=1))
        self.assertEqual(trail["unreadable"], [])
        self.assertEqual([lane["lane"] for lane in trail["lanes"]], ["demo#12"])
        return trail["lanes"][0]

    def test_a_second_turn_end_dropped_by_the_debounce_is_cause_a(self) -> None:
        self.end_turn("Blocked at merge: merge status checking.")
        self.chief_handles_its_mailbox()
        self.end_turn("Still checking; stopping as told.")
        lane = self.lane_an_hour_later()
        self.assertEqual([t["verdict"] for t in lane["turns"]], ["debounced", "published"])
        self.assertIsNotNone(lane["turns"][0]["since_s"])
        self.assertEqual(lane["cause"], "A", lane)

    def test_a_second_turn_end_the_chief_handled_is_cause_b(self) -> None:
        self.end_turn("Blocked at merge: merge status checking.")
        self.chief_handles_its_mailbox()
        past = time.time() - chief_inbox.TURN_END_DEBOUNCE_SECONDS - 1
        os.utime(chief_inbox.stamp_path(self.inbox, "turn-end", SID), (past, past))
        self.end_turn("Still checking; stopping as told.")
        self.chief_handles_its_mailbox()
        lane = self.lane_an_hour_later()
        self.assertEqual([(t["verdict"], t["chief"]) for t in lane["turns"]], [("published", "handled")] * 2)
        self.assertEqual(lane["cause"], "B", lane)

    def test_the_finish_step_waits_the_status_out_and_merges(self) -> None:
        statuses = ["checking"] * 3 + ["mergeable"]
        merges = []

        def glab(args):
            if args[:2] == ["mr", "merge"]:
                merges.append(statuses[0])
                refused = statuses[0] != "mergeable"
                return subprocess.CompletedProcess(args, int(refused), "", "405 Method Not Allowed" if refused else "")
            status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
            state = "merged" if merges and merges[-1] == "mergeable" else "opened"
            body = {"iid": 7, "state": state, "detailed_merge_status": status, "description": "Closes #12"}
            return subprocess.CompletedProcess(args, 0, json.dumps(body), "")

        args = SimpleNamespace(ref="demo#12", branch="fix/12-x", ask=True, owner="me", project=None, plan_file=None)
        out = io.StringIO()
        with mock.patch("time.sleep"), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = lite_merge.cmd_merge(args, glab)
        self.assertEqual((code, out.getvalue().split()[0]), (0, "MERGE=merged"), out.getvalue())
        self.assertGreater(len(merges), 1)
        self.assertFalse((self.state / "chief-plan.json").exists(), "a settling status is no question for the owner")


if __name__ == "__main__":
    unittest.main()
