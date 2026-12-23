"""`chief_ops.py open`: the rails, the single POST, the lane mark and the delivery verdict."""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from test_chief_lanes import StubbedLauncherCase, _board, _card, _ops, chief_inbox

from chief import lite_lanes, lite_open


class OpenTests(StubbedLauncherCase):
    """`open` against the loopback stub: the rails, the single POST and the delivery verdict."""

    def setUp(self) -> None:
        super().setUp()
        self.stub.routes.update({
            "/api/apps": (200, {"apps": [{"id": "demo", "name": "demo", "kind": "claude-code"},
                                         {"id": "tray", "name": "tray", "kind": "tray"}]}),
            "/api/board": _board(),
            "/api/board/chief/settings": (200, {"settings": {"worker_cap": 2, "worker_cap_scope": "all"}}),
            "/api/apps/demo/launch": (200, {"session": {"session_id": "plain-1"}}),
            "/api/claude-code/sessions/plain-1/input": (200, {"delivered": True, "reason": "unverified"}),
        })
        self.message = self.state / "message.txt"
        self.message.write_text("Say hello\nto the team.", encoding="utf-8")
        for name in ("LAUNCH_POLL_WINDOW", "LAUNCH_POLL_INTERVAL"):
            patcher = mock.patch.object(lite_open, name, 0)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _open(self, *extra: str) -> tuple:
        return _ops("open", "demo", "--settle", "0", "--timeout", "0", "--poll-interval", "0",
                    "--base-url", self.stub.url, *extra)

    def _user_turn(self, text: str) -> None:
        self.stub.routes["/api/claude-code/sessions/plain-1/transcript"] = (
            200, {"available": True, "entries": [{"kind": "user", "text": text}]})

    def _managed_row(self) -> dict:
        return json.loads((self.state / "chief-managed.json").read_text(encoding="utf-8"))["plain-1"]

    def test_without_a_message_it_opens_a_managed_lane(self) -> None:
        code, out = self._open()
        self.assertEqual(code, 0, out)
        self.assertIn("OPENED session=plain-1 repo=demo", out)
        self.assertIn("MESSAGE=none", out)
        launch = self.stub.posts[0][1]
        self.assertEqual({k: launch[k] for k in ("mode", "agent")}, {"mode": "pty", "agent": "copilot"})
        self.assertEqual(launch["request_id"], out.split("REQUEST_ID=")[1].split()[0])
        self.assertEqual(len(self.stub.posts), 1)
        self.assertIn("PROMPT_DELIVERED=none", out)
        self.assertEqual(self._managed_row()["dispatch_id"], out.split("DISPATCH_ID=")[1].split()[0])

    def test_message_seen_as_the_first_user_turn_is_opened_and_delivered(self) -> None:
        self._user_turn("Say hello to the team.")
        code, out = self._open("--message-file", str(self.message))
        self.assertEqual(code, 0, out)
        self.assertIn("OPENED session=plain-1 repo=demo", out)
        self.assertIn("DELIVERED sid=plain-1", out)
        self.assertEqual([path for path, _ in self.stub.posts],
                         ["/api/apps/demo/launch", "/api/claude-code/sessions/plain-1/input"])

    def test_a_message_the_launcher_accepted_but_copilot_never_got_is_stranded_not_opened(self) -> None:
        # The launcher answers `delivered: true` for text a still-drawing TUI drops; the
        # transcript staying empty is the only truth.
        self.stub.routes["/api/claude-code/sessions/plain-1/transcript"] = (
            200, {"available": False, "reason": "no_transcript", "entries": []})
        code, out = self._open("--message-file", str(self.message))
        self.assertEqual(code, 1)
        self.assertNotIn("OPENED", out)
        self.assertIn("STRANDED sid=plain-1", out)
        self.assertIn("SESSION_LIVE session=plain-1", out)
        inputs = [path for path, _ in self.stub.posts if path.endswith("/input")]
        self.assertEqual(len(inputs), 1, "the message is never resent")

    def test_an_unreadable_transcript_is_unknown_not_opened(self) -> None:
        code, out = self._open("--message-file", str(self.message))
        self.assertEqual(code, 1)
        self.assertNotIn("OPENED", out)
        self.assertIn("UNKNOWN sid=plain-1", out)

    def test_the_launcher_naming_the_input_undelivered_is_stranded(self) -> None:
        self.stub.routes["/api/claude-code/sessions/plain-1/input"] = (502, {"detail": "not echoed"})
        code, out = self._open("--message-file", str(self.message))
        self.assertEqual(code, 1)
        self.assertIn("STRANDED sid=plain-1", out)

    def test_occupied_project_is_refused_before_any_post(self) -> None:
        self.stub.routes["/api/board"] = _board(_card("other", "demo"))
        code, out = self._open()
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("REFUSED=repo already has a live session"), out)
        self.assertEqual(self.stub.posts, [])

    def test_worker_cap_is_refused_before_any_post(self) -> None:
        self.stub.routes["/api/board"] = _board(_card("a", "x"), _card("b", "y"))
        code, out = self._open()
        self.assertEqual(code, 1)
        self.assertIn("REFUSED=at/over worker cap: 2/2 alive", out)
        self.assertEqual(self.stub.posts, [])

    def test_an_unread_session_list_is_refused_before_any_post(self) -> None:
        self.stub.routes["/api/board"] = _board(live_sessions={"available": False})
        code, out = self._open()
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED=session list not read", out)
        self.assertEqual(self.stub.posts, [])

    def test_a_stale_board_copy_is_refused_before_any_post(self) -> None:
        self.stub.routes["/api/board"] = self.stub.routes["/api/board?fresh=1"] = _board(stale=True, age_seconds=3.0)
        code, out = self._open()
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED=sessions stale", out)
        self.assertEqual(self.stub.posts, [])

    def test_unknown_or_non_coding_project_is_refused(self) -> None:
        for repo in ("nowhere", "tray"):
            code, out = _ops("open", repo, "--base-url", self.stub.url)
            self.assertEqual(code, 1, repo)
            self.assertIn("REFUSED=no Coding project named", out)
        self.assertEqual(self.stub.posts, [])

    def test_an_empty_message_file_is_refused_before_launching(self) -> None:
        self.message.write_text("  \n", encoding="utf-8")
        code, out = self._open("--message-file", str(self.message))
        self.assertEqual(code, 1)
        self.assertIn("REFUSED=message file is empty", out)
        self.assertEqual(self.stub.posts, [])

    def test_a_launcher_refusal_is_reported_with_its_reason(self) -> None:
        self.stub.routes["/api/apps/demo/launch"] = (409, {"detail": "demo: behind origin"})
        code, out = self._open()
        self.assertEqual(code, 1)
        self.assertIn("REFUSED=the launcher refused the launch (HTTP 409)", out)

    def test_a_5xx_launch_is_unconfirmed_and_sends_no_message(self) -> None:
        self.stub.routes["/api/apps/demo/launch"] = (503, {"detail": "busy"})
        code, out = self._open("--message-file", str(self.message))
        self.assertEqual(code, 1)
        self.assertIn("OPEN=unconfirmed reason=http-503; then the launcher holds no record", out)
        self.assertIn("LAUNCHED=unknown", out)
        self.assertEqual([path for path, _ in self.stub.posts], ["/api/apps/demo/launch"])

    def test_a_lane_opened_for_issue_work_reaches_the_mailbox_when_it_ends(self) -> None:
        self.message.write_text("/issue-start 7 --brief lane.md", encoding="utf-8")
        self._user_turn("/issue-start 7 --brief lane.md")
        marked_after_posts: list = []
        real_mark = lite_lanes.chief_managed.mark

        def mark(*a, **kw):
            marked_after_posts.append([path for path, _ in self.stub.posts])
            return real_mark(*a, **kw)

        with mock.patch.object(lite_lanes.chief_managed, "mark", side_effect=mark):
            code, out = self._open("--message-file", str(self.message), "--issue", "7")
        self.assertEqual(code, 0, out)
        self.assertEqual(marked_after_posts, [["/api/apps/demo/launch"]], "marked before its first message")
        dispatch_id = out.split("DISPATCH_ID=")[1].split()[0]
        # The lane's own agentStop, as its hook runs it.
        with mock.patch.dict(os.environ, {"APP_LAUNCHER_SESSION_ID": "plain-1"}):
            event = json.loads(chief_inbox.record({}, "agentStop").read_text(encoding="utf-8"))
        self.assertEqual((event["kind"], event["repo"], event["number"], event["dispatch_id"]),
                         ("turn-end", "demo", 7, dispatch_id))

    def test_a_free_text_open_reaches_the_mailbox_when_its_turn_ends(self) -> None:
        self._user_turn("Say hello to the team.")
        code, out = self._open("--message-file", str(self.message))
        self.assertEqual(code, 0, out)
        with mock.patch.dict(os.environ, {"APP_LAUNCHER_SESSION_ID": "plain-1"}):
            written = chief_inbox.record({}, "agentStop")
        self.assertIsNotNone(written, "the turn end left no mailbox event")
        event = json.loads(written.read_text(encoding="utf-8"))
        self.assertEqual((event["kind"], event["repo"], event["number"], event["dispatch_id"]),
                         ("turn-end", "demo", None, out.split("DISPATCH_ID=")[1].split()[0]))

    def test_a_lane_that_could_not_be_marked_exits_non_zero(self) -> None:
        self._user_turn("Say hello to the team.")
        for extra in ((), ("--message-file", str(self.message))):
            with mock.patch.object(lite_lanes.chief_managed, "mark", side_effect=OSError("disk full")):
                code, out = self._open(*extra)
            self.assertEqual(code, 1, out)
            self.assertIn("WARNING=lane not marked chief-managed (disk full)", out)
            self.assertIn("LAUNCHED=yes", out)

    def test_a_lane_skill_steered_into_an_unmanaged_session_is_refused(self) -> None:
        """`say` is the other way to start lane work: into a session nobody marked, it never reports."""
        steer = "Now run /upstream-sync --dry-run"
        refusal = lite_lanes._unmanaged_lane_steer("plain-1", steer)
        self.assertIsNotNone(refusal)
        self.assertIn("chief_managed.py mark plain-1", refusal)
        self.assertIsNone(lite_lanes._unmanaged_lane_steer("plain-1", "keep going with the gate"))
        lite_lanes.chief_managed.mark("plain-1", "demo", 7)
        self.assertIsNone(lite_lanes._unmanaged_lane_steer("plain-1", steer))

    def test_a_queue_lane_with_no_issue_is_managed_with_no_number(self) -> None:
        self.message.write_text("/upstream-sync", encoding="utf-8")
        self._user_turn("/upstream-sync")
        code, out = self._open("--message-file", str(self.message))
        self.assertEqual(code, 0, out)
        row = self._managed_row()
        self.assertEqual((row["repo"], row["number"]), ("demo", None))


if __name__ == "__main__":
    unittest.main()
