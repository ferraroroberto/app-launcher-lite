"""Tests for the unknown-verifier close-out, `chief_ops.py crosscheck`, the yolo retry guard and the lane model clamp.

Run:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills" / "_lib"))
sys.path.append(str(Path(__file__).resolve().parent.parent))

import chief_plan  # noqa: E402
from test_chief_lanes import DispatchCase, _board, _card, _ops  # noqa: E402

from chief import autopilot, dispatch_retry, drain, lite_crosscheck  # noqa: E402
from chief_tests.test_chief_autopilot import AutopilotCase  # noqa: E402

STOP = "/api/claude-code/sessions/lane-1/stop"
START = "/api/board/issues/start"


class UnknownVerifierAutopilotTests(AutopilotCase):
    def _unknown(self, why: str = "glab timed out") -> dict:
        return {"verify": lambda _repo: ("UNKNOWN", why)}

    def test_issue_and_merge_request_agreeing_close_the_lane_and_note_the_gap(self) -> None:
        self._event()
        code, out = self._run(self._facts(**self._unknown()))
        self.assertEqual(code, 0, out)
        self.assertIn("action=closed", out)
        self.assertEqual([path for path, _ in self.stub.posts], [STOP])
        row = chief_plan.load(self.plan)["history"][0]
        self.assertEqual(row["status"], "merged")
        self.assertIn("verifier unknown (glab timed out); merge request merged, issue closed", row["note"])

    def test_the_lane_is_stopped_before_the_same_pass_drains_the_queue(self) -> None:
        self._event()
        seen = []

        def fake_drain(_args) -> int:
            seen.append([path for path, _ in self.stub.posts])
            print("DRAIN=ok")
            return 0

        with mock.patch.object(drain, "cmd_drain", fake_drain):
            code, out = self._run(self._facts(**self._unknown()))
        self.assertEqual((code, seen), (0, [[STOP]]), out)

    def test_a_merge_request_that_is_not_merged_is_not_closed_on_an_unknown_verifier(self) -> None:
        for over, action in (({"mr_merged": lambda *_: False}, "left"), ({"mr_merged": lambda *_: None}, "unknown")):
            with self.subTest(action):
                event = self._event(action)
                code, out = self._run(self._facts(**self._unknown(), **over))
                self.assertIn(f"action={action} ", out)
                self.assertTrue(event.exists())
                event.unlink()
        self.assertEqual((self.stub.posts, chief_plan.load(self.plan)["queue"][0]["status"]), ([], "building"))


class CrosscheckTests(AutopilotCase):
    def _crosscheck(self, issue: dict, merged, *extra: str) -> tuple:
        with mock.patch.object(autopilot, "fetch_issue", lambda *_: issue), \
                mock.patch.object(autopilot, "fetch_mr_merged", lambda *_: merged):
            return _ops("crosscheck", "demo#7", "--plan-file", str(self.plan), "--base-url", self.stub.url,
                        "--why", "glab timed out", *extra)

    def _waiting(self) -> list:
        return [row["id"] for row in chief_plan.load(self.plan)["waiting_on_owner"]]

    def test_agreeing_sources_stop_the_lane_then_mark_the_row_merged_with_the_gap(self) -> None:
        issue = {"state": "CLOSED", "labels": [], "mrs": [("demo", 3)]}
        code, out = self._crosscheck(issue, True, "--sid", "lane-1")
        self.assertEqual(code, 0, out)
        self.assertIn("CROSSCHECK=merged ref=demo#7", out)
        self.assertLess(out.index("STOPPED=lane-1"), out.index("PLAN=merged"))
        self.assertEqual([path for path, _ in self.stub.posts], [STOP])
        row = chief_plan.load(self.plan)["history"][0]
        self.assertEqual(row["status"], "merged")
        self.assertIn("verifier unknown (glab timed out)", row["note"])
        self.assertEqual(self._waiting(), [])

    def test_a_lane_that_will_not_stop_leaves_the_plan_alone(self) -> None:
        self.stub.routes[STOP] = (500, {"detail": "no"})
        issue = {"state": "CLOSED", "labels": [], "mrs": [("demo", 3)]}
        code, out = self._crosscheck(issue, True, "--sid", "lane-1")
        self.assertEqual(code, 1, out)
        self.assertIn("STOP=unconfirmed", out)
        self.assertEqual(chief_plan.load(self.plan)["queue"][0]["status"], "building")

    def test_disagreeing_or_unread_sources_file_one_board_question(self) -> None:
        closed = {"state": "CLOSED", "labels": [], "mrs": [("demo", 3)]}
        for name, issue, merged in (
            ("unmerged", closed, False),
            ("unread-request", closed, None),
            ("open-but-merged", {"state": "OPEN", "labels": [], "mrs": [("demo", 3)]}, True),
            ("unread-issue", {"error": "boom"}, None),
        ):
            with self.subTest(name):
                code, out = self._crosscheck(issue, merged, "--sid", "lane-1")
                self.assertEqual(code, 1, out)
                self.assertIn("CROSSCHECK=asked", out)
        self.assertEqual(self._waiting(), ["crosscheck-demo-7"])
        self.assertIn("already-waiting", out)
        self.assertEqual((self.stub.posts, chief_plan.load(self.plan)["queue"][0]["status"]), ([], "building"))

    def test_an_unfinished_issue_asks_nothing(self) -> None:
        code, out = self._crosscheck({"state": "OPEN", "labels": [], "mrs": []}, False)
        self.assertEqual(code, 1, out)
        self.assertIn("CROSSCHECK=not-merged", out)
        self.assertEqual(self._waiting(), [])

    def test_agreement_is_pure(self) -> None:
        closed = {"state": "CLOSED", "mrs": [("demo", 3)]}
        self.assertEqual(lite_crosscheck.agreement(closed, [False, True])[0], "merged")
        self.assertEqual(lite_crosscheck.agreement({"state": "CLOSED", "mrs": []}, [])[0], "disagree")


class RetryKeepsItsModeTests(DispatchCase):
    def setUp(self) -> None:
        super().setUp()
        self.stub.routes[START] = (200, {"session": {"session_id": "lane-1"}})

    def _dispatch(self, *extra: str) -> tuple:
        self.stub.posts.clear()
        return _ops("dispatch", "demo", "7", "--base-url", self.stub.url, *extra)

    def _occupy(self, busy: bool) -> None:
        self.stub.routes["/api/board"] = _board(_card("old", "demo")) if busy else _board()

    def test_a_retry_after_a_refused_start_never_adds_yolo(self) -> None:
        self._occupy(True)
        code, out = self._dispatch()
        self.assertEqual(code, 1, out)
        self.assertIn("repo already has a live session", out)
        self._occupy(False)
        code, out = self._dispatch("--mode", "yolo", "--yolo-confirmed")
        self.assertEqual(code, 1, out)
        self.assertIn("never adds yolo", out)
        self.assertEqual(self.stub.posts, [])
        code, out = self._dispatch()
        self.assertEqual(code, 0, out)
        self.assertEqual([body["mode"] for _, body in self.stub.posts], ["start"])

    def test_a_started_lane_clears_the_note_and_a_first_yolo_is_not_an_escalation(self) -> None:
        self._occupy(True)
        self.assertEqual(self._dispatch()[0], 1)
        self._occupy(False)
        self.assertEqual(self._dispatch()[0], 0)
        self.assertEqual(self._dispatch("--mode", "yolo", "--yolo-confirmed")[0], 0)
        self._occupy(True)
        self.assertEqual(self._dispatch("--mode", "yolo", "--yolo-confirmed")[0], 1)
        self._occupy(False)
        self.assertEqual(self._dispatch("--mode", "yolo", "--yolo-confirmed")[0], 0)

    def test_the_note_expires(self) -> None:
        self._occupy(True)
        self._dispatch()
        self._occupy(False)
        with mock.patch.object(dispatch_retry, "RETRY_WINDOW_SECONDS", 0.0):
            code, out = self._dispatch("--mode", "yolo", "--yolo-confirmed")
        self.assertEqual(code, 0, out)

    def test_an_unreadable_note_file_refuses_yolo_and_not_a_plain_start(self) -> None:
        (self.state / dispatch_retry.LEDGER_FILENAME).write_text("not json", encoding="utf-8")
        code, out = self._dispatch("--mode", "yolo", "--yolo-confirmed")
        self.assertEqual(code, 1, out)
        self.assertIn("yolo retry not ruled out", out)
        self.assertEqual(self._dispatch()[0], 0)


class LaneModelClampTests(DispatchCase):
    def setUp(self) -> None:
        super().setUp()
        self.stub.routes[START] = (200, {"session": {"session_id": "lane-1"}})
        self.stub.routes["/api/board/chief/settings"] = (200, {"settings": {
            "worker_cap": 2, "worker_cap_scope": "all", "subagent_model": "mai-code-2-flash"}})

    def _dispatch(self, *extra: str) -> str:
        self.stub.posts.clear()
        (self.state / "chief-managed.json").unlink(missing_ok=True)
        code, out = _ops("dispatch", "demo", "7", *extra, "--base-url", self.stub.url)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.stub.posts[0][1]["model"], "mai-code-2-flash")
        return out

    def test_a_set_subagent_model_clamps_every_lane_and_says_so(self) -> None:
        out = self._dispatch("--model", "gpt-6-luna")
        self.assertIn("MODEL_CLAMPED=asked=gpt-6-luna runs=mai-code-2-flash", out)
        out = self._dispatch()
        self.assertIn("MODEL_CLAMPED=asked=default runs=mai-code-2-flash", out)

    def test_the_subagent_model_itself_is_sent_without_a_clamp_line(self) -> None:
        self.assertNotIn("MODEL_CLAMPED", self._dispatch("--model", "mai-code-2-flash"))

    def test_inherit_keeps_the_asked_model_without_a_clamp_line(self) -> None:
        self.stub.routes["/api/board/chief/settings"] = (200, {"settings": {
            "worker_cap": 2, "worker_cap_scope": "all", "subagent_model": "inherit"}})
        self.stub.posts.clear()
        (self.state / "chief-managed.json").unlink(missing_ok=True)
        code, out = _ops("dispatch", "demo", "7", "--model", "gpt-6-luna", "--base-url", self.stub.url)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.stub.posts[0][1]["model"], "gpt-6-luna")
        self.assertNotIn("MODEL_CLAMPED", out)


if __name__ == "__main__":
    unittest.main()
