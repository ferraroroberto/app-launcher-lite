"""Tests for the lite chief lane verbs and GitLab verify (stdlib unittest).

Run:  python -m unittest discover -s tests -v

`dispatch` runs against a loopback stub of app-launcher-lite's endpoints, so the
rails, the chief-managed mark and the unconfirmed-spawn path are exercised end
to end without spawning a real lane. glab is replaced by a fake runner.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_lib"))
# Appended: a hook module must never shadow a skills/_lib module of the same name.
sys.path.append(str(REPO / "hooks"))

import chief_inbox  # noqa: E402
import chief_ops  # noqa: E402
import chief_plan  # noqa: E402
import git_run  # noqa: E402

from chief import (  # noqa: E402
    drain,
    launcher,
    lite_lanes,
    lite_open,
    lite_stop,
    lite_trust,
    lite_verify,
    plan_gate,
)

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _ops(*argv: str) -> tuple:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = chief_ops.main(list(argv))
    return code, out.getvalue()


def _card(sid: str, repo: str) -> dict:
    return {"session_id": sid, "repo": repo, "project": repo, "alive": True, "status": "working",
            "label": "", "cwd": f"E:/x/{repo}"}


def _board(*cards: dict, **extra) -> tuple:
    """A fresh `/api/board` reply whose session list was read, holding `cards`."""
    return 200, {"columns": {"claude_turn": list(cards), "your_turn": []},
                 "live_sessions": {"available": True}, "stale": False, **extra}


class StubLauncher:
    """A loopback HTTP server answering the lite launcher endpoints from a dict.

    A route is `(status, body)` or a callable `(method, body) -> (status, body)`; `delays`
    holds seconds a path waits before answering, the injected slow launcher."""

    def __init__(self) -> None:
        self.routes: dict = {}
        self.delays: dict = {}
        self.posts: list = []
        self.paths: list = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def _answer(self, body_in: Optional[dict] = None) -> None:
                stub.paths.append(self.path)
                time.sleep(stub.delays.get(self.path, 0))
                route = stub.routes.get(self.path, (404, {"detail": "no route"}))
                status, body = route(self.command, body_in) if callable(route) else route
                raw = json.dumps(body).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass  # the client gave up first: the injected-delay case

            def do_GET(self) -> None:
                self._answer()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body_in = json.loads(self.rfile.read(length) or b"{}")
                stub.posts.append((self.path, body_in))
                self._answer(body_in)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


_SKILLS_READY = {"ready": True, "refusal": None, "source": "bundled", "folder": "", "skills": []}


class StubbedLauncherCase(unittest.TestCase):
    """A scratch state dir, the chief's own session id and a loopback launcher stub per test."""

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.state = Path(self._td.name)
        self.enterContext(mock.patch.object(lite_lanes, "_board_lists", lambda *_: True))  # releases the repo hold
        env = {"COPILOT_HOOKS_STATE_DIR": str(self.state), "APP_LAUNCHER_SESSION_ID": "chief-sid"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stub = StubLauncher()
        self.addCleanup(self.stub.close)
        trust = mock.patch.object(lite_trust, "trust_refusal", return_value=None)  # test_chief_trust has the real one
        self.trust = trust.start()
        self.addCleanup(trust.stop)


class DispatchCase(StubbedLauncherCase):
    def setUp(self) -> None:
        super().setUp()
        self.stub.routes.update({
            "/api/board": _board(),
            "/api/board/chief/settings": (200, {"settings": {"worker_cap": 2, "worker_cap_scope": "all"}}),
            "/api/board/chief/skills": (200, _SKILLS_READY),
            "/api/jobs": (200, {"jobs": []}),
        })
        issue = mock.patch.object(launcher, "fetch_issue_state",
                                  return_value={"repo": "demo", "number": 7, "labels": []})
        issue.start()
        self.addCleanup(issue.stop)


class DispatchTests(DispatchCase):
    def test_success_marks_the_session_chief_managed(self) -> None:
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})
        code, out = _ops("dispatch", "demo", "7", "--model", "gpt-6-luna", "--base-url", self.stub.url)
        self.assertEqual(code, 0, out)
        self.assertIn("DISPATCHED session=lane-1 repo=demo issue=7", out)
        dispatch_id = out.split("DISPATCH_ID=")[1].split()[0]
        self.assertEqual([(path, {k: v for k, v in body.items() if k != "brief"}) for path, body in self.stub.posts],
                         [("/api/board/issues/start",
                           {"repo": "demo", "number": 7, "mode": "start", "model": "gpt-6-luna"})])
        row = json.loads((self.state / "chief-managed.json").read_text(encoding="utf-8"))["lane-1"]
        self.assertEqual((row["repo"], row["number"], row["dispatch_id"]), ("demo", 7, dispatch_id))

    def test_cap_zero_is_refused_before_any_post(self) -> None:
        self.stub.routes["/api/board/chief/settings"] = (
            200, {"settings": {"worker_cap": 0, "worker_cap_scope": "all"}})
        code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url)
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED=at/over worker cap: 0/0 alive", out)
        self.assertEqual(self.stub.posts, [])

    def _cap(self, cap: int, scope: str = "all") -> None:
        self.stub.routes["/api/board/chief/settings"] = (
            200, {"settings": {"worker_cap": cap, "worker_cap_scope": scope}})

    def _live(self, *cards: dict, **board) -> None:
        self.stub.routes["/api/board"] = _board(*cards, **board)

    def _owner_asked(self, repo: str = "demo") -> tuple:
        return _ops("dispatch", repo, "7", "--owner-asked", "--base-url", self.stub.url)

    def test_cap_zero_owner_asked_starts_one_lane_and_refuses_a_second(self) -> None:
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})
        # A session the owner opened by hand is not a chief lane, even in the `all` scope.
        for scope in ("all", "chief"):
            self._cap(0, scope)
            (self.state / "chief-managed.json").unlink(missing_ok=True)
            (self.state / "chief-owner-asked.json").unlink(missing_ok=True)
            self.stub.posts.clear()
            self._live(_card("by-hand", "other"))
            code, out = self._owner_asked()
            self.assertEqual(code, 0, out)
            self.assertIn("DISPATCHED session=lane-1", out)
            self._live(_card("by-hand", "other"), _card("lane-1", "demo"))
            code, out = self._owner_asked("second")
            self.assertEqual(code, 1, out)
            self.assertIn("REFUSED=worker cap 0 allows one owner-asked lane at a time: 1 chief lane(s) alive", out)
            self.assertEqual(len(self.stub.posts), 1)

    def test_cap_zero_owner_asked_starts_nothing_when_live_lanes_are_not_confirmed(self) -> None:
        self._cap(0)
        self._live()
        (self.state / "chief-managed.json").write_text("not json", encoding="utf-8")
        code, out = self._owner_asked()
        self.assertEqual(code, 1, out)
        self.assertIn("chief-managed.json is not JSON", out)
        self.assertEqual(self.stub.posts, [])

    def test_a_second_owner_asked_lane_waits_while_the_board_does_not_list_the_first(self) -> None:
        self._cap(0)
        self._live()
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})
        self.assertEqual(self._owner_asked()[0], 0)
        code, out = self._owner_asked("second")
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED=worker cap 0 allows one owner-asked lane at a time: demo#7 (session lane-1)", out)
        self.assertEqual(len(self.stub.posts), 1)
        # Stopped by the chief, or listed by the Board as ended: the next one starts.
        lite_stop.record_stop("lane-1")
        self.assertEqual(self._owner_asked("second")[0], 0)
        self._live({**_card("lane-1", "second"), "alive": False})
        self.assertEqual(self._owner_asked("third")[0], 0)

    def test_an_unconfirmed_owner_asked_start_holds_the_next_and_a_refused_one_does_not(self) -> None:
        self._cap(0)
        self._live()
        for status, verdict in ((409, "REFUSED=launcher refused the start"), (503, "DISPATCH=unconfirmed")):
            self.stub.routes["/api/board/issues/start"] = (status, {"detail": "no"})
            code, out = self._owner_asked()
            self.assertIn(verdict, out)
        code, out = self._owner_asked("second")
        self.assertEqual(code, 1, out)
        self.assertIn("demo#7 (session not confirmed)", out)
        self.assertEqual(len(self.stub.posts), 2)
        hold = self.state / "chief-owner-asked.json"
        row = json.loads(hold.read_text(encoding="utf-8"))
        hold.write_text(json.dumps({**row, "at": row["at"] - 600}), encoding="utf-8")
        self.assertIn("DISPATCH=unconfirmed", self._owner_asked("second")[1])
        hold.write_text("not json", encoding="utf-8")
        self.assertIn("live chief lanes not confirmed: chief-owner-asked.json unreadable", self._owner_asked("new")[1])
        self.assertEqual(len(self.stub.posts), 3)

    def test_a_stale_board_copy_is_refused_at_every_cap(self) -> None:
        for cap in (1, 3, 0):
            self._cap(cap)
            self._live(stale=True, age_seconds=4.2)
            for flags in ((), ("--owner-asked",)):
                code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url, *flags)
                self.assertEqual(code, 1, out)
                self.assertIn("REFUSED=sessions stale: the Board answered with a copy 4.2s old", out)
                self.assertIn("retry", out)
        self._cap(3)
        self.stub.routes["/api/board"] = (200, {"columns": {}, "live_sessions": {"available": True}})
        code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url)
        self.assertIn("REFUSED=sessions stale not ruled out", out)
        self.assertEqual(self.stub.posts, [])

    def test_owner_asked_changes_nothing_above_cap_zero(self) -> None:
        self._live(_card("a", "x"), _card("b", "y"))
        code, out = self._owner_asked()
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED=at/over worker cap: 2/2 alive", out)
        self.assertEqual(self.stub.posts, [])

    def test_owner_asked_never_reads_an_unreadable_cap_as_zero(self) -> None:
        self.stub.routes["/api/board/chief/settings"] = (500, {"detail": "unreadable"})
        self._live()
        code, out = self._owner_asked()
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.stub.posts, [])

    def test_an_unread_session_list_is_refused_never_counted_as_zero_lanes(self) -> None:
        for cap in (1, 3, 0):
            self._cap(cap)
            for unread in ({"available": False, "error": "session-host unreachable"}, None):
                self._live(live_sessions=unread)
                for flags in ((), ("--owner-asked",)):
                    code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url, *flags)
                    self.assertEqual(code, 1, out)
                    self.assertIn("REFUSED=session list not read", out)
                    self.assertNotIn("worker cap", out)
        self.assertEqual(self.stub.posts, [])

    def test_every_dispatch_brief_opens_with_this_checkouts_skills(self) -> None:
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})
        brief = self.state / "brief.md"
        brief.write_text("Scope: only the docs.", encoding="utf-8")
        skills = (REPO / "skills").as_posix()
        for extra, mode, tail in ((), "start", ""), (("--brief-file", str(brief)), "start", "Scope: only the docs."),                 ((("--mode", "yolo", "--yolo-confirmed")), "yolo", ""):
            self.stub.posts.clear()
            code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url, *extra)
            self.assertEqual(code, 0, out)
            sent = self.stub.posts[0][1]["brief"]
            self.assertTrue(sent.startswith("This is an app-launcher-lite lane on GitLab."), sent)
            self.assertIn(f"{skills}/issue-{mode}/SKILL.md", sent)
            self.assertIn(f"{skills}/issue-finish/SKILL.md", sent)
            self.assertIn("Keep going until the issue is merged or you are genuinely blocked.", sent)
            self.assertIn("exactly one adversarial review per yolo run", sent)
            self.assertIn(tail, sent)
            self.assertTrue(sent.rstrip().endswith(plan_gate.NO_PLAN_GATE_RULE), sent)

    def _dispatched_brief(self, *extra: str) -> str:
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})
        self.stub.posts.clear()
        code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url, *extra)
        self.assertEqual(code, 0, out)
        return self.stub.posts[0][1]["brief"]

    def test_a_dispatched_lane_builds_straight_through_by_default(self) -> None:
        brief = self.state / "brief.md"
        brief.write_text("Scope: only the docs.", encoding="utf-8")
        for extra in ((), ("--brief-file", str(brief)), ("--mode", "yolo", "--yolo-confirmed")):
            sent = self._dispatched_brief(*extra)
            self.assertEqual(sent.count(plan_gate.NO_PLAN_GATE_RULE), 1, sent)
            self.assertNotIn(plan_gate.KEEP_PLAN_GATE_RULE, sent)

    def test_plan_gate_keeps_the_gate_for_one_lane(self) -> None:
        brief = self.state / "brief.md"
        brief.write_text("Scope: only the docs.", encoding="utf-8")
        for extra in (("--plan-gate",), ("--plan-gate", "--brief-file", str(brief))):
            sent = self._dispatched_brief(*extra)
            self.assertEqual(sent.count(plan_gate.KEEP_PLAN_GATE_RULE), 1, sent)
            self.assertNotIn(plan_gate.NO_PLAN_GATE_RULE, sent)

    def test_a_brief_that_states_its_own_stance_is_not_given_a_second_one(self) -> None:
        brief = self.state / "brief.md"
        brief.write_text("There is no plan gate for this run: build straight away.", encoding="utf-8")
        sent = self._dispatched_brief("--brief-file", str(brief))
        self.assertNotIn(plan_gate.NO_PLAN_GATE_RULE, sent)
        self.assertEqual(sent.lower().count("no plan gate"), 1, sent)

    def test_plan_gate_overrides_a_stance_the_brief_already_waives(self) -> None:
        text = plan_gate.with_plan_gate_stance("Scope.", False)
        self.assertEqual(text, "Scope.\n\n" + plan_gate.NO_PLAN_GATE_RULE + "\n")
        kept = plan_gate.with_plan_gate_stance(text, True)
        self.assertEqual(kept, "Scope.\n\n" + plan_gate.KEEP_PLAN_GATE_RULE + "\n")
        self.assertEqual(plan_gate.with_plan_gate_stance(kept, True), kept)

    def test_a_drained_row_dispatches_without_the_plan_gate(self) -> None:
        brief = self.state / "row-brief.md"
        brief.write_text("Scope: one row.", encoding="utf-8")
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})
        row = {"repo": "demo", "ref": "#7", "model": None}
        sid, out = drain._dispatch_one(SimpleNamespace(base_url=self.stub.url), row, str(brief))
        self.assertEqual(sid, "lane-1", out)
        sent = self.stub.posts[0][1]["brief"]
        self.assertTrue(sent.rstrip().endswith(plan_gate.NO_PLAN_GATE_RULE), sent)

    def test_a_configured_skills_folder_is_the_one_the_brief_names(self) -> None:
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})
        self.stub.routes["/api/board/chief/skills"] = (
            200, {**_SKILLS_READY, "source": "skills_dir", "folder": "D:/own-skills"})
        code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url)
        self.assertEqual(code, 0, out)
        sent = self.stub.posts[0][1]["brief"]
        self.assertIn("D:/own-skills/issue-start/SKILL.md", sent)
        self.assertIn("D:/own-skills/issue-finish/SKILL.md", sent)
        # Lite's GitLab helpers stay its own.
        self.assertIn(f"{(REPO / 'skills').as_posix()}/_lib", sent)

    def test_a_missing_skill_is_refused_before_any_post_naming_it(self) -> None:
        why = "issue skills not ready: missing skill issue-start (no issue-start/SKILL.md in D:/own-skills)."
        self.stub.routes["/api/board/chief/skills"] = (200, {"ready": False, "refusal": why})
        code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url)
        self.assertEqual(code, 1)
        self.assertIn(f"REFUSED={why}", out)
        self.assertEqual(self.stub.posts, [])

    def test_an_unanswered_skills_check_is_not_confirmed_and_refused(self) -> None:
        del self.stub.routes["/api/board/chief/skills"]
        code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url)
        self.assertEqual(code, 1)
        self.assertIn("REFUSED=issue skills not confirmed", out)
        self.assertEqual(self.stub.posts, [])

    def test_a_4xx_start_prints_the_launchers_reason(self) -> None:
        self.stub.routes["/api/board/issues/start"] = (409, {"detail": "issue skills not ready: missing skill issue-yolo"})
        code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url)
        self.assertEqual(code, 1)
        self.assertIn("REFUSED=launcher refused the start (http-409): issue skills not ready: missing skill issue-yolo", out)

    def test_the_preamble_does_not_make_a_brief_fleet_wide(self) -> None:
        from chief import rails
        self.assertFalse(rails.is_fleet_wide_brief(lite_lanes.lane_preamble("start")))

    def test_occupied_repo_is_refused_before_any_post(self) -> None:
        self.stub.routes["/api/board"] = _board(_card("other", "demo"))
        code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("REFUSED="), out)
        self.assertEqual(self.stub.posts, [])

    def test_needs_owner_label_is_refused(self) -> None:
        with mock.patch.object(launcher, "fetch_issue_state",
                               return_value={"repo": "demo", "number": 7, "labels": [{"name": "needs-owner"}]}):
            code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url)
        self.assertEqual(code, 1)
        self.assertIn("REFUSED=needs-owner", out)
        self.assertEqual(self.stub.posts, [])

    def test_a_5xx_start_is_unconfirmed_not_refused(self) -> None:
        self.stub.routes["/api/board/issues/start"] = (503, {"detail": "busy"})
        code, out = _ops("dispatch", "demo", "7", "--base-url", self.stub.url)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("DISPATCH=unconfirmed reason=http-503"), out)
        self.assertEqual(len(self.stub.posts), 1)

    def test_non_loopback_base_url_is_refused(self) -> None:
        code, _out = _ops("board", "--base-url", "http://example.com")
        self.assertEqual(code, 2)


class UnreadViewTests(StubbedLauncherCase):
    """A session list the launcher could not read is `unknown` in every view, never free slots."""

    def setUp(self) -> None:
        super().setUp()
        settings = {"worker_cap": 3, "worker_cap_scope": "all", "auto_drain": True}
        self.stub.routes.update({
            "/api/board": _board(live_sessions={"available": False, "error": "session-host unreachable"}),
            "/api/board/chief/settings": (200, {"settings": settings}),
        })
        self.plan = self.state / "chief-plan.json"
        chief_plan.update(self.plan, lambda doc: chief_plan.add_item(doc, "demo#7", "A row"))
        for name, answer in (("fetch_open_issues", ([], [])),):
            patcher = mock.patch.object(drain, name, return_value=answer)
            patcher.start()
            self.addCleanup(patcher.stop)
        issue = mock.patch.object(launcher, "fetch_issue_state", return_value={"state": "OPEN", "labels": []})
        issue.start()
        self.addCleanup(issue.stop)

    def _view(self, *argv: str) -> tuple:
        return _ops(*argv, "--base-url", self.stub.url)

    def test_sessions(self) -> None:
        code, out = self._view("sessions")
        self.assertEqual(code, 1, out)
        self.assertIn("OCCUPANCY=unknown reason=session list not read", out)
        self.assertIn("session-host unreachable", out)
        self.assertNotIn("no repo currently occupied", out)
        _code, out = self._view("sessions", "--json")
        self.assertEqual(json.loads(out)["occupancy"], "unknown")

    def test_slots_idle(self) -> None:
        _code, out = self._view("slots-idle", "--plan-file", str(self.plan))
        self.assertTrue(out.startswith("SLOTS_IDLE=unknown reason=session list not read"), out)

    def test_startable(self) -> None:
        _code, out = self._view("startable", "--plan-file", str(self.plan))
        self.assertTrue(out.startswith("STARTABLE=unknown reason=session list not read"), out)

    def test_drain_dry_run(self) -> None:
        _code, out = self._view("drain", "--dry-run", "--plan-file", str(self.plan))
        self.assertIn("DRAIN=dry-run added=0 dispatched=unknown free_slots=unknown", out)
        self.assertIn("SLOTS_IDLE=unknown reason=session list not read", out)

    def test_a_real_drain_records_unknown_for_the_stop_hook(self) -> None:
        code, out = self._view("drain", "--plan-file", str(self.plan))
        self.assertEqual(code, 1, out)
        self.assertIn("DRAIN=unknown reason=sessions-unread", out)
        _code, out = self._view("slots-idle", "--plan-file", str(self.plan))
        self.assertTrue(out.startswith("SLOTS_IDLE=unknown reason=session list not read"), out)
        self.assertEqual(self.stub.posts, [])


class BoardTests(StubbedLauncherCase):
    def test_board_reads_running_jobs_from_the_board_not_api_jobs(self) -> None:
        self.stub.routes["/api/board"] = (200, {"columns": {}, "running_jobs": ["cleanup-fleet-x"]})
        code, out = _ops("board", "--base-url", self.stub.url)
        self.assertEqual(code, 0)
        self.assertIn("fleet jobs running: cleanup-fleet-x", out)
        self.assertNotIn("/api/jobs", self.stub.paths)

    def test_board_without_running_jobs_says_unknown(self) -> None:
        self.stub.routes["/api/board"] = (200, {"columns": {}, "running_jobs": None})
        _code, out = _ops("board", "--base-url", self.stub.url)
        self.assertIn("fleet jobs running: ? (board carries no running_jobs)", out)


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

    def test_without_a_message_it_opens_and_marks_nothing(self) -> None:
        code, out = self._open()
        self.assertEqual(code, 0, out)
        self.assertIn("OPENED session=plain-1 repo=demo", out)
        self.assertIn("MESSAGE=none", out)
        launch = self.stub.posts[0][1]
        self.assertEqual({k: launch[k] for k in ("mode", "agent")}, {"mode": "pty", "agent": "copilot"})
        self.assertEqual(launch["request_id"], out.split("REQUEST_ID=")[1].split()[0])
        self.assertEqual(len(self.stub.posts), 1)
        self.assertIn("PROMPT_DELIVERED=none", out)
        self.assertFalse((self.state / "chief-managed.json").exists())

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
        self.stub.routes["/api/board"] = _board(stale=True, age_seconds=3.0)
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

    def test_a_lane_skill_in_a_plain_open_is_refused_before_launching(self) -> None:
        for text in ("/issue-start 7 --brief lane.md", "Please run /upstream-sync now."):
            self.message.write_text(text, encoding="utf-8")
            code, out = self._open("--message-file", str(self.message))
            self.assertEqual(code, 1, text)
            self.assertIn("REFUSED=the message runs lane work", out)
        self.assertEqual(self.stub.posts, [])
        self.assertFalse((self.state / "chief-managed.json").exists())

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
        code, out = self._open("--message-file", str(self.message), "--lane")
        self.assertEqual(code, 0, out)
        row = json.loads((self.state / "chief-managed.json").read_text(encoding="utf-8"))["plain-1"]
        self.assertEqual((row["repo"], row["number"]), ("demo", None))


class StopTests(StubbedLauncherCase):
    """`stop` marks a confirmed stop, so the stopped lane wakes the chief for nothing."""

    def setUp(self) -> None:
        super().setUp()
        self.inbox = self.state / "chief-inbox"
        self.mark = self.inbox / ".stopped-lane-1.stamp"
        self.stub.routes.update({
            "/api/board": (200, {"columns": {"claude_turn": [_card("lane-1", "demo")], "your_turn": []}}),
            "/api/claude-code/sessions/lane-1/stop": (200, {"ok": True}),
        })
        lite_lanes.chief_managed.mark("lane-1", "demo", 7)

    def _hook(self, event: str, sid: str = "lane-1") -> Optional[Path]:
        with mock.patch.dict(os.environ, {"APP_LAUNCHER_SESSION_ID": sid}):
            return chief_inbox.record({}, event)

    def _stop(self) -> tuple:
        return _ops("stop", "lane-1", "--base-url", self.stub.url)

    def test_a_stopped_lane_s_later_events_leave_nothing_pending(self) -> None:
        code, out = self._stop()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines(), ["STOPPED sid=lane-1 mode=quit", "STOP_MARK=written swept=0"])
        self.assertTrue(self.mark.exists())
        self.assertIsNone(self._hook("agentStop"))
        self.assertIsNone(self._hook("sessionEnd"))
        self.assertEqual(_ops("inbox", "--count")[1].strip(), "PENDING=0")

    def test_stop_sweeps_the_unclaimed_events_and_leaves_a_claimed_one(self) -> None:
        self._hook("agentStop")
        self.assertEqual(_ops("inbox", "--base-url", self.stub.url)[0], 0)
        claimed = list((self.inbox / ".claimed").iterdir())
        self._hook("sessionEnd")
        failed = {"kind": "turn-failed", "launcher_sid": "lane-1"}
        (self.inbox / "1-failed.json").write_text(json.dumps(failed), encoding="utf-8")
        lite_lanes.chief_managed.mark("lane-2", "other", 8)
        other = self._hook("sessionEnd", "lane-2")
        self.assertIn("STOP_MARK=written swept=2", self._stop()[1])
        self.assertEqual(list(self.inbox.glob("*.json")), [other])
        self.assertEqual(list((self.inbox / ".claimed").iterdir()), claimed)

    def _timed_out_stop(self, board: object) -> tuple:
        """`stop` whose POST goes unanswered, followed by this one board read."""
        with mock.patch.object(launcher, "resolve_sid_via_board", return_value=("lane-1", None)),                 mock.patch.object(launcher, "_request", side_effect=[TimeoutError(), board]):
            return self._stop()

    def test_a_stop_that_is_not_confirmed_writes_no_mark(self) -> None:
        live = _board(_card("lane-1", "demo"))[1]
        unread = _board(live_sessions={"available": False, "error": "session-host unreachable"})[1]
        for board, verdict in ((live, "STILL_LIVE"), (TimeoutError(), "UNCONFIRMED"),
                               (unread, "UNCONFIRMED=timeout"), ({"columns": {}}, "UNCONFIRMED=timeout")):
            code, out = self._timed_out_stop(board)
            self.assertEqual(code, 1, out)
            self.assertIn(verdict, out)
            self.assertNotIn("STOPPED", out)
            self.assertNotIn("STOP_MARK", out)
            self.assertFalse(self.mark.exists())
        self.assertIn("session list not read", self._timed_out_stop(unread)[1])

    def test_a_stale_board_copy_never_confirms_a_timed_out_stop(self) -> None:
        """A copy built before the stop landed shows the lane alive, one built before the lane
        started shows it absent: neither is a verdict, and neither writes a mark."""
        alive = _card("lane-1", "demo")
        no_flag = _board(alive)[1]
        del no_flag["stale"]
        for board in (_board(alive, stale=True, age_seconds=4.2)[1], _board(stale=True)[1], no_flag):
            code, out = self._timed_out_stop(board)
            self.assertEqual(code, 1, out)
            self.assertIn("UNCONFIRMED=timeout after", out)
            self.assertIn("sid=lane-1 mode=quit", out)
            self.assertIn("stale", out)
            self.assertNotIn("STOPPED", out)
            self.assertNotIn("STILL_LIVE", out)
            self.assertNotIn("STOP_MARK", out)
            self.assertFalse(self.mark.exists())

    def test_a_fresh_board_copy_still_reports_the_verdict(self) -> None:
        code, out = self._timed_out_stop(_board(_card("lane-1", "demo"), stale=False)[1])
        self.assertEqual((code, "STILL_LIVE" in out), (1, True), out)
        code, out = self._timed_out_stop(_board(stale=False)[1])
        self.assertEqual((code, "STOPPED sid=lane-1" in out), (0, True), out)

    def test_a_timed_out_stop_is_confirmed_by_a_read_list_without_the_lane(self) -> None:
        code, out = self._timed_out_stop(_board()[1])
        self.assertEqual(code, 0, out)
        self.assertIn("STOPPED sid=lane-1 mode=quit (stop timed out", out)
        self.assertTrue(self.mark.exists())


class FileTests(StubbedLauncherCase):
    def setUp(self) -> None:
        super().setUp()
        self.body = self.state / "body.md"
        self.body.write_text("## What\n\nSomething.\n", encoding="utf-8")

    def _file(self, *extra: str, title: str = "A title") -> tuple:
        return _ops("file", "demo", "--title", title, "--body-file", str(self.body),
                    "--base-url", self.stub.url, *extra)

    def test_files_through_the_launcher_route_and_prints_the_number(self) -> None:
        self.stub.routes["/api/board/issues/file"] = (
            200, {"repo": "demo", "url": "https://gitlab.example/g/demo/-/issues/12"})
        code, out = self._file()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines(), ["FILED=demo#12", "URL=https://gitlab.example/g/demo/-/issues/12"])
        self.assertEqual(self.stub.posts, [("/api/board/issues/file", {
            "repo": "demo", "title": "A title", "body": "## What\n\nSomething.\n"})])

    def test_a_4xx_is_refused_with_the_launchers_reason(self) -> None:
        self.stub.routes["/api/board/issues/file"] = (404, {"detail": "no project named demo"})
        code, out = self._file()
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("REFUSED=the launcher refused the filing (HTTP 404)"), out)
        self.assertIn("no project named demo", out)

    def test_a_5xx_is_unconfirmed_not_refused(self) -> None:
        self.stub.routes["/api/board/issues/file"] = (502, {"detail": "glab could not file the issue"})
        code, out = self._file()
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("UNCONFIRMED="), out)
        self.assertNotIn("FILED=", out)

    def test_a_reply_without_an_issue_number_is_unconfirmed_not_filed(self) -> None:
        self.stub.routes["/api/board/issues/file"] = (200, {"repo": "demo", "url": "https://gitlab.example/g/demo"})
        code, out = self._file()
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("UNCONFIRMED="), out)
        self.assertNotIn("FILED=", out)

    def test_an_empty_title_or_body_is_refused_before_any_post(self) -> None:
        code, out = self._file(title="  ")
        self.assertEqual((code, out.strip()), (1, "REFUSED=title is empty"))
        self.body.write_text("\n", encoding="utf-8")
        code, out = self._file()
        self.assertEqual(code, 1)
        self.assertIn("REFUSED=body file is empty", out)
        code, out = _ops("file", "demo", "--title", "T", "--body-file", str(self.state / "missing.md"),
                         "--base-url", self.stub.url)
        self.assertEqual(code, 1)
        self.assertIn("REFUSED=body file unreadable", out)
        self.assertEqual(self.stub.posts, [])

    def test_a_silent_launcher_is_unconfirmed(self) -> None:
        self.stub.routes["/api/board/issues/file"] = (200, {})
        with mock.patch.object(launcher, "_request", side_effect=TimeoutError("timed out")):
            code, out = self._file()
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("UNCONFIRMED=no answer within"), out)

    def test_issue_number_reads_both_gitlab_url_shapes(self) -> None:
        from chief import lite_file
        self.assertEqual(lite_file.issue_number("https://h/g/p/-/issues/7"), 7)
        self.assertEqual(lite_file.issue_number("https://h/g/p/issues/8/"), 8)
        self.assertEqual(lite_file.issue_number("https://h/g/p/-/work_items/9"), 9)
        self.assertIsNone(lite_file.issue_number("https://h/g/p/-/merge_requests/10"))
        self.assertIsNone(lite_file.issue_number(None))


class GlabIssueTests(unittest.TestCase):
    def test_glab_issue_is_normalised_to_the_gh_row(self) -> None:
        row = launcher.normalise_glab_issue(
            {"iid": 5, "title": "T", "state": "opened", "labels": ["needs-owner", "bug"],
             "updated_at": "2026-11-17T08:00:00Z"}, "demo")
        self.assertEqual(row, {"repo": "demo", "number": 5, "title": "T", "state": "OPEN",
                               "labels": [{"name": "needs-owner"}, {"name": "bug"}],
                               "updatedAt": "2026-11-17T08:00:00Z"})

    def test_missing_glab_is_an_error_row_not_a_crash(self) -> None:
        with mock.patch.object(launcher, "run_glab", side_effect=FileNotFoundError):
            self.assertEqual(launcher.fetch_issue_state("demo", 5, owner="me")["error"], "glab not installed")
            code, out = _ops("issues", "demo#5", "--owner", "me")
        self.assertEqual((code, out), (0, "demo#5: error: glab not installed\n"))


def _fake_glab(states: list, returncode: int = 0):
    def run(_args):
        body = json.dumps([{"iid": 1, "state": s} for s in states])
        return subprocess.CompletedProcess(_args, returncode, stdout=body, stderr="boom")
    return run


class VerifyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.repo = Path(self._td.name) / "demo"
        self.repo.mkdir()
        # A user-level core.hooksPath (author allowlists, signing) must not reach a throwaway repo.
        for cmd in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"],
                    ["config", "user.name", "t"], ["config", "core.hooksPath", str(self.repo / ".no-hooks")],
                    ["commit", "-q", "--allow-empty", "-m", "x"],
                    ["checkout", "-q", "-b", "feat/1-x"]):
            subprocess.run(["git", "-C", str(self.repo), *cmd], check=True, capture_output=True,
                           timeout=30, creationflags=NO_WINDOW)

    def _args(self, expect: str, **kw) -> SimpleNamespace:
        base = dict(repo=str(self.repo), expect=expect, branch=None, default_branch="main",
                    owner="me", project=None)
        base.update(kw)
        return SimpleNamespace(**base)

    def test_mr_open_clean_and_missing(self) -> None:
        self.assertEqual(lite_verify.run_verify(self._args("mr-open"), _fake_glab(["opened"])),
                         ("CLEAN", "feat/1-x", None))
        status, _branch, reason = lite_verify.run_verify(self._args("mr-open"), _fake_glab(["closed"]))
        self.assertEqual(status, "DIRTY")
        self.assertIn("no open merge request from feat/1-x", reason)

    def test_merged_needs_default_branch_and_a_merged_mr(self) -> None:
        status, _b, reason = lite_verify.run_verify(self._args("merged", branch="feat/1-x"), _fake_glab(["merged"]))
        self.assertEqual((status, reason), ("DIRTY", "on feat/1-x, not back on main"))
        subprocess.run(["git", "-C", str(self.repo), "checkout", "-q", "main"], check=True,
                       capture_output=True, timeout=30, creationflags=NO_WINDOW)
        self.assertEqual(lite_verify.run_verify(self._args("merged", branch="feat/1-x"), _fake_glab(["merged"]))[0],
                         "CLEAN")
        status, _b, reason = lite_verify.run_verify(self._args("merged"), _fake_glab(["merged"]))
        self.assertEqual((status, reason), ("UNKNOWN", "--branch is needed to find the lane's merge request"))

    def test_unknowns_are_never_clean_or_dirty(self) -> None:
        def missing(_args):
            raise FileNotFoundError
        self.assertEqual(lite_verify.run_verify(self._args("mr-open"), missing)[::2], ("UNKNOWN", "glab not installed"))
        self.assertEqual(lite_verify.run_verify(self._args("mr-open"), _fake_glab([], returncode=1))[0], "UNKNOWN")
        self.assertEqual(lite_verify.run_verify(self._args("mr-open", repo="no-such-repo-anywhere"),
                                                _fake_glab(["opened"]))[0], "UNKNOWN")

    def test_old_git_without_show_current_still_gives_a_verdict(self) -> None:
        real = git_run.run_git

        def git_before_2_22(args, **kw):
            if "--show-current" in args:
                return subprocess.CompletedProcess(args, 129, stdout="", stderr="error: unknown option `show-current'\n")
            return real(args, **kw)

        subprocess.run(["git", "-C", str(self.repo), "checkout", "-q", "main"], check=True,
                       capture_output=True, timeout=30, creationflags=NO_WINDOW)
        with mock.patch.object(git_run, "run_git", git_before_2_22), mock.patch.object(lite_verify, "run_git", git_before_2_22):
            self.assertEqual(lite_verify.run_verify(self._args("merged", branch="feat/1-x"), _fake_glab(["merged"])),
                             ("CLEAN", "main", None))

    def test_current_branch_names_the_branch_and_is_empty_when_detached(self) -> None:
        self.assertEqual(git_run.current_branch(self.repo), "feat/1-x")
        subprocess.run(["git", "-C", str(self.repo), "checkout", "-q", "--detach"], check=True,
                       capture_output=True, timeout=30, creationflags=NO_WINDOW)
        self.assertEqual(git_run.current_branch(self.repo), "")

    def test_current_branch_of_a_folder_that_is_no_repository_is_unreadable_not_detached(self) -> None:
        with tempfile.TemporaryDirectory() as bare:
            with self.assertRaises(git_run.Unreadable):
                git_run.current_branch(Path(bare))

    def test_dirty_tree_wins(self) -> None:
        (self.repo / "f.txt").write_text("x", encoding="utf-8")
        status, _b, reason = lite_verify.run_verify(self._args("mr-open"), _fake_glab(["opened"]))
        self.assertEqual((status, reason), ("DIRTY", "uncommitted changes in the checkout"))


if __name__ == "__main__":
    unittest.main()
