"""`chief_ops.py startable`, the launcher fallback wake's read, the stale-Board re-read and the Board's Remove question (stdlib unittest).

Run:  python -m unittest discover -s tests -v

The Board read and the issue read are fakes; the plan and drain's ledger are real
files in a temporary state folder, so the row rule under test is drain's own.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Dict, Optional
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_lib"))

import chief_ops  # noqa: E402
import chief_plan  # noqa: E402
import chief_plan_dismiss as dismiss  # noqa: E402

from chief import drain, group_repos, journal, launcher  # noqa: E402

sys.path.append(str(Path(__file__).resolve().parent))
from test_chief_lanes import DispatchCase, StubbedLauncherCase, _board, _card, _ops  # noqa: E402

CHIEF_SID = "chief-sid"
# The chief's own card and one live lane, in `busy-repo`.
COLUMNS = {"claude_turn": [{"alive": True, "session_id": "lane", "project": "busy-repo"}],
           "your_turn": [{"alive": True, "session_id": CHIEF_SID, "project": "chief-folder"}]}


class StartableTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.plan = Path(folder.name) / "chief-plan.json"
        self.issues: dict = {}
        self.reads: list = []
        self.board: object = {"columns": COLUMNS, "live_sessions": {"available": True}, "stale": False}
        for patcher in (
            mock.patch.dict(os.environ, {"COPILOT_HOOKS_STATE_DIR": folder.name,
                                         "APP_LAUNCHER_SESSION_ID": CHIEF_SID}),
            mock.patch.object(launcher, "_request", self._request),
            mock.patch.object(launcher, "fetch_issue_state", self._issue),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _request(self, base_url: str, path: str, **kwargs: object) -> object:
        if isinstance(self.board, Exception):
            raise self.board
        return self.board

    def _issue(self, repo: str, number: int, owner: object = None) -> dict:
        ref = f"{repo}#{number}"
        self.reads.append(ref)
        return self.issues.get(ref, {"state": "OPEN", "labels": []})

    def _queue(self, ref: str, **fields: str) -> None:
        chief_plan.update(self.plan, lambda doc: chief_plan.add_item(doc, ref, "A row", **fields))

    def _line(self) -> str:
        args = argparse.Namespace(plan_file=str(self.plan), base_url=launcher.DEFAULT_BASE_URL)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(drain.cmd_startable(args), 0)
        return out.getvalue().strip()

    def _held_rows(self) -> None:
        """Two unmet dependencies, one busy repo, one owner step: none can start."""
        self.issues["app#4"] = {"state": "OPEN", "labels": [{"name": "needs-owner"}]}
        self._queue("app#1", after="dep#9")
        self._queue("app#2", after="dep#8")
        self._queue("busy-repo#3", after="no-lane:busy-repo")
        self._queue("app#4")

    def test_only_held_rows_is_no(self) -> None:
        self._held_rows()
        self.assertEqual(self._line(), "STARTABLE=no reason=rows-held queued=4")

    def test_one_row_that_can_start_is_yes_even_without_a_brief(self) -> None:
        """A merged dependency frees its row; the chief writes the brief when it dispatches."""
        self._held_rows()
        self._queue("free#5", after="dep#7 no-lane:free")
        self.issues["dep#7"] = {"state": "CLOSED", "labels": []}
        self.assertEqual(self._line(), "STARTABLE=yes ref=free#5")

    def test_an_open_slots_idle_ask_covers_the_slot_before_any_read(self) -> None:
        self._queue("free#5")
        chief_plan.update(self.plan, lambda doc: chief_plan.add_question(
            doc, "No agreed work left. Queue more?", item_id=drain.IDLE_ASK_ID))
        self.assertEqual(self._line(), "STARTABLE=no reason=slots-idle-asked")
        self.assertEqual(self.reads, [])

    def test_a_read_that_cannot_answer_is_unknown_never_no(self) -> None:
        self._held_rows()
        self.issues["dep#9"] = {"error": "glab timed out"}
        self.assertEqual(self._line(), "STARTABLE=unknown reason=app#1 after-unmet (dep#9 (unreadable))")
        self.issues = {"app#6": {"error": "glab timed out"}}
        self._queue("app#6")
        self.assertIn("STARTABLE=yes ref=app#4", self._line())  # a startable row outranks an unknown
        self.board = urllib.error.URLError("refused")
        self.assertTrue(self._line().startswith("STARTABLE=unknown reason=state-unreadable"))

    def test_a_drain_owned_row_needs_only_a_free_repo(self) -> None:
        drain.remember(drain.ledger_file(), [{"ref": "busy-repo#3", "kind": "docs"}])
        self._queue("busy-repo#3")
        self.assertEqual(self._line(), "STARTABLE=no reason=rows-held queued=1")
        drain.remember(drain.ledger_file(), [{"ref": "app#6", "kind": "docs"}])
        self._queue("app#6")
        self.assertEqual(self._line(), "STARTABLE=yes ref=app#6")
        self.assertEqual(self.reads, [])


# ---- a stale Board copy before a lane starts --------------------------------------
# On a box whose every Board build runs past the launcher's 1.5 s deadline, `/api/board` keeps
# answering with an earlier copy (`stale: true`). `dispatch`, `open` and `drain` read once more with
# `?fresh=1`, which waits for a build started after it asked; the idle-slot and startable lines
# never count free slots on a stale copy.

FRESH = "/api/board?fresh=1"
_STALE = _board(stale=True, age_seconds=35.8)


class StaleDispatchTests(DispatchCase):
    def setUp(self) -> None:
        super().setUp()
        self.stub.routes["/api/board"] = _STALE
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})

    def _dispatch(self) -> tuple:
        return _ops("dispatch", "demo", "7", "--base-url", self.stub.url)

    def test_a_stale_copy_is_read_once_more_and_a_fresh_one_dispatches(self) -> None:
        self.stub.routes[FRESH] = _board()
        code, out = self._dispatch()
        self.assertEqual(code, 0, out)
        self.assertIn("DISPATCHED session=lane-1 repo=demo issue=7", out)
        self.assertEqual(self.stub.paths.count(FRESH), 1)
        self.assertEqual(len(self.stub.posts), 1)

    def test_a_copy_still_stale_after_the_re_read_is_refused(self) -> None:
        self.stub.routes[FRESH] = _STALE
        code, out = self._dispatch()
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED=sessions stale", out)
        self.assertEqual(self.stub.paths.count(FRESH), 1)
        self.assertEqual(self.stub.posts, [])

    def test_repeated_retries_on_stale_copies_never_open_a_second_lane(self) -> None:
        self.stub.routes[FRESH] = _board()
        self.assertEqual(self._dispatch()[0], 0)
        # The plain poll still serves the copy from before lane-1; the fresh read lists it.
        self.stub.routes[FRESH] = _board(_card("lane-1", "demo"))
        for _ in range(3):
            code, out = self._dispatch()
            self.assertEqual(code, 1, out)
            self.assertIn("REFUSED=repo already has a live session", out)
        self.stub.routes[FRESH] = _STALE
        for _ in range(3):
            self.assertIn("REFUSED=sessions stale", self._dispatch()[1])
        self.assertEqual(len(self.stub.posts), 1)


class StaleViewTests(DispatchCase):
    """A stale copy with a queued row: `unknown reason=sessions-stale`, never a dispatch hint."""

    def setUp(self) -> None:
        super().setUp()
        self.stub.routes.update({
            "/api/board": _STALE, FRESH: _STALE,
            "/api/board/chief/settings": (200, {"settings": {"worker_cap": 3, "worker_cap_scope": "all",
                                                             "auto_drain": True,
                                                             "chief_ask_when_lane_free": True}}),
        })
        self.plan = self.state / "chief-plan.json"
        brief = self.state / "brief.md"
        brief.write_text("Fix it.", encoding="utf-8")
        chief_plan.update(self.plan, lambda doc: chief_plan.add_item(doc, "demo#7", "A row", brief=str(brief)))
        patcher = mock.patch.object(drain, "fetch_open_issues", return_value=([], []))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _view(self, *argv: str) -> tuple:
        return _ops(*argv, "--plan-file", str(self.plan), "--base-url", self.stub.url)

    def test_slots_idle_and_startable(self) -> None:
        self.assertEqual(self._view("slots-idle")[1].splitlines()[0], "SLOTS_IDLE=unknown reason=sessions-stale")
        self.assertEqual(self._view("startable")[1].strip(), "STARTABLE=unknown reason=sessions-stale")
        self.assertNotIn(FRESH, self.stub.paths)  # the Stop hook's few seconds allow no wait

    def test_a_drain_on_a_copy_still_stale_starts_nothing_and_says_so(self) -> None:
        code, out = self._view("drain")
        self.assertEqual(code, 1, out)
        self.assertIn("DRAIN=unknown reason=sessions-stale", out)
        self.assertNotIn("dispatchable", out)
        self.assertEqual(self.stub.posts, [])
        self.assertTrue(self._view("slots-idle")[1].startswith("SLOTS_IDLE=unknown reason=sessions-stale"))

    def test_a_drain_dispatches_when_the_re_read_is_fresh(self) -> None:
        self.stub.routes[FRESH] = _board()
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})
        code, out = self._view("drain")
        self.assertEqual(code, 0, out)
        self.assertIn("DRAIN_DISPATCHED=demo#7 session=lane-1", out)
        self.assertEqual(len(self.stub.posts), 1)


# Remove question on the Board (`chief_plan_dismiss.py`, `plan dismiss`): the re-ask guard
# and the dismissed idle-slots question `slots-idle` reads.
class DismissTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.plan = Path(folder.name) / "chief-plan.json"
        for patcher in (mock.patch.dict(os.environ, {"COPILOT_HOOKS_STATE_DIR": folder.name}),
                        mock.patch.object(group_repos, "membership", return_value=(True, "g"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        chief_plan.update(self.plan, lambda d: [chief_plan.add_question(d, q) for q in ("First?", "Merge it?")])

    def _doc(self) -> dict:
        return chief_plan.load(self.plan)

    def _ops(self, *argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(chief_ops.main(["plan", "--plan-file", str(self.plan), *argv]), 0)
        return out.getvalue()

    def _journal(self) -> list:
        lines = self.plan.with_name("chief-journal.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def test_dismiss_removes_journals_dismissed_and_undo_restores_in_place(self) -> None:
        row = dismiss.dismiss_question_file(self.plan, "q1", self._doc()["updated_at"])
        self.assertEqual(row["text"], "First?")
        self.assertEqual([w["id"] for w in self._doc()["waiting_on_owner"]], ["q2"])
        self.assertEqual(self._journal()[-1]["kind"], "dismissed")
        self.assertEqual(self._journal()[-1]["actor"], "board")
        dismiss.restore_question_file(self.plan, "q1")
        self.assertEqual([w["id"] for w in self._doc()["waiting_on_owner"]], ["q1", "q2"])
        with self.assertRaises(chief_plan.NothingWaiting):
            dismiss.restore_question_file(self.plan, "q1")

    def test_a_plan_written_since_is_stale_and_nothing_is_removed(self) -> None:
        shown = self._doc()["updated_at"]
        chief_plan.update(self.plan, lambda d: None, now=chief_plan.datetime(2030, 1, 1))
        with self.assertRaises(dismiss.StalePlan):
            dismiss.dismiss_question_file(self.plan, "q1", shown)
        self.assertEqual(len(self._doc()["waiting_on_owner"]), 2)
        with self.assertRaises(chief_plan.NothingWaiting):
            dismiss.dismiss_question_file(self.plan, "q9", self._doc()["updated_at"])

    def test_the_chief_asking_the_same_question_again_writes_nothing(self) -> None:
        self._ops("dismiss", "q2", "--updated-at", self._doc()["updated_at"])
        self.assertIn("ASK=dismissed id=q2", self._ops("ask", "merge  it?"))
        self.assertIn("ASK=dismissed id=q2", self._ops("wait", "Merge it?"))
        self.assertEqual([w["id"] for w in self._doc()["waiting_on_owner"]], ["q1"])
        self.assertIn("id=q2", self._ops("ask", "Another question?"))
        # Undo with the auto id reissued meanwhile: the question returns under the next free id.
        restored = dismiss.restore_question_file(self.plan, "q2")
        self.assertEqual(restored["id"], "q3")
        self.assertIn("DISMISS=stale", self._ops("dismiss", "q1", "--updated-at", "2000-01-01T00:00:00Z"))

    def test_a_dismissed_idle_ask_covers_only_the_count_it_first_saw(self) -> None:
        chief_plan.update(self.plan, lambda d: chief_plan.add_question(d, "Idle slots?", item_id="slots-idle"))
        dismiss.dismiss_question_file(self.plan, "slots-idle", self._doc()["updated_at"])
        self.assertIsNotNone(dismiss.asked_again(self.plan, "Other words", "slots-idle"))
        args = argparse.Namespace(plan_file=str(self.plan), base_url="http://x")
        with mock.patch.object(drain, "_fixed_idle_line", return_value=None), \
                mock.patch.object(drain, "read_last", side_effect=["SLOTS_IDLE=2 free=2", "SLOTS_IDLE=2 free=2",
                                                                   "SLOTS_IDLE=3 free=3"]):
            outs = []
            for _ in range(3):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    drain.cmd_slots_idle(args)
                outs.append(out.getvalue())
        self.assertIn("SLOTS_COVERED=slots-idle", outs[0])
        self.assertIn("SLOTS_COVERED=slots-idle", outs[1])
        self.assertNotIn("SLOTS_COVERED", outs[2])
        # The new count cleared the record: the chief may ask about it.
        self.assertIsNone(dismiss.asked_again(self.plan, "Idle slots?", "slots-idle"))


class AskWhenLaneFreeTests(StubbedLauncherCase):

    """The global "Ask when a lane is free" setting: only a literal true asks about idle slots."""



    def setUp(self) -> None:

        super().setUp()

        self.plan = self.state / "chief-plan.json"

        chief_plan.update(self.plan, lambda doc: chief_plan.add_item(doc, "demo#7", "A row"))

        # A free slot and a startable row: the case that raises the idle-slot question today.

        self.stub.routes["/api/board"] = _board()

        for target, value in (("fetch_open_issues", ([], [])),):

            patcher = mock.patch.object(drain, target, return_value=value)

            patcher.start()

            self.addCleanup(patcher.stop)



    def _slots_idle(self, settings: Optional[dict], **route) -> str:

        reply = (200, {"settings": settings}) if settings is not None else route.get("reply", (500, {}))

        self.stub.routes["/api/board/chief/settings"] = reply

        _code, out = _ops("slots-idle", "--plan-file", str(self.plan), "--base-url", self.stub.url)

        return out



    def _base(self, **extra) -> dict:

        return {"worker_cap": 3, "worker_cap_scope": "all", "auto_drain": True, **extra}



    def test_off_prints_ask_off_and_counts_nothing(self) -> None:

        out = self._slots_idle(self._base(chief_ask_when_lane_free=False))

        self.assertEqual(out.strip(), "SLOTS_IDLE=off reason=ask-off")

        self.assertNotIn("/api/board", self.stub.paths[1:])



    def test_missing_is_off(self) -> None:

        self.assertEqual(self._slots_idle(self._base()).strip(), "SLOTS_IDLE=off reason=ask-off")



    def test_unreadable_is_off(self) -> None:

        self.assertEqual(self._slots_idle(None).strip(), "SLOTS_IDLE=off reason=ask-off")



    def test_a_value_that_is_not_a_boolean_is_off(self) -> None:

        for junk in ("true", 1, None):

            out = self._slots_idle(self._base(chief_ask_when_lane_free=junk))

            self.assertEqual(out.strip(), "SLOTS_IDLE=off reason=ask-off", junk)



    def test_on_counts_the_idle_slots_as_before(self) -> None:

        out = self._slots_idle(self._base(chief_ask_when_lane_free=True))

        self.assertTrue(out.startswith("SLOTS_IDLE=3 reason="), out)



    def test_a_cap_of_zero_still_wins(self) -> None:

        out = self._slots_idle({"worker_cap": 0, "chief_ask_when_lane_free": True})

        self.assertEqual(out.strip(), "SLOTS_IDLE=0")



    def test_a_recorded_line_never_outlives_the_switch(self) -> None:

        drain.record_last("SLOTS_IDLE=2 reason=no-eligible-rows")

        out = self._slots_idle(self._base(chief_ask_when_lane_free=False))

        self.assertEqual(out.strip(), "SLOTS_IDLE=off reason=ask-off")



    def test_drain_prints_the_off_line_for_free_slots(self) -> None:

        for setting, expected in ((False, "SLOTS_IDLE=off reason=ask-off"), (True, "SLOTS_IDLE=3 reason=")):

            chief_plan.update(self.plan, lambda doc: chief_plan.set_item(doc, "demo#7", status="parked", kind="umbrella"))

            self.stub.routes["/api/board/chief/settings"] = (

                200, {"settings": self._base(chief_ask_when_lane_free=setting, copilot_models=[])})

            _code, out = _ops("drain", "--dry-run", "--plan-file", str(self.plan), "--base-url", self.stub.url)

            self.assertIn(expected, out, out)

            self.assertEqual(out.count("SLOTS_IDLE="), 1, out)


_UNBLOCK_CLOSED = {"state": "CLOSED", "labels": []}
_UNBLOCK_OPEN = {"state": "OPEN", "labels": []}


# ---- a parked blocked-by row goes back to queued when its blocker closes --------------


class UnblockTests(DispatchCase):
    def setUp(self) -> None:
        super().setUp()
        self.stub.routes["/api/board/chief/settings"] = (200, {"settings": {
            "worker_cap": 3, "worker_cap_scope": "all", "auto_drain": True, "chief_ask_when_lane_free": True}})
        self.plan = self.state / "chief-plan.json"
        self.brief = self.state / "brief.md"
        self.brief.write_text("Fix it.", encoding="utf-8")
        self.states: Dict[str, dict] = {}
        self.reads: list = []
        patcher = mock.patch.object(launcher, "fetch_issue_state", self._issue)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _issue(self, repo: str, number: int, owner: object = None) -> dict:
        self.reads.append(f"{repo}#{number}")
        return self.states.get(f"{repo}#{number}", _UNBLOCK_OPEN)

    def _park(self, ref: str, kind: str, blocker: str = "") -> None:
        repo, local = chief_plan.split_ref(ref)
        row = {"repo": repo, "ref": local, "title": f"title {ref}", "status": "parked", "kind": kind,
               "brief": str(self.brief)}
        if blocker:
            row["blocked_by"] = blocker
        chief_plan.update(self.plan, lambda doc: doc["queue"].append(row))

    def _run(self, verb: str = "drain", dry_run: bool = False) -> str:
        args = argparse.Namespace(dry_run=dry_run, plan_file=str(self.plan), base_url=self.stub.url)
        func = {"drain": lambda: drain.cmd_drain(args, fetch=lambda: ([], [])),
                "slots-idle": lambda: drain.cmd_slots_idle(args),
                "startable": lambda: drain.cmd_startable(args)}[verb]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            func()
        return out.getvalue()

    def _rows(self) -> dict:
        return {f"{row['repo']}{row['ref']}": row for row in chief_plan.load(self.plan)["queue"]}

    def _notes(self) -> list:
        path = journal.journal_for_plan(self.plan)
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [e["text"] for e in map(json.loads, filter(None, lines)) if e["text"].startswith("unblocked:")]

    def test_a_closed_blocker_requeues_the_row_and_only_that_one(self) -> None:
        self.states["dep#10"] = _UNBLOCK_CLOSED
        self.states["dep#30"] = {"error": "glab timed out"}
        self._park("app#1", "blocked-by", "dep#10")
        self._park("app#2", "blocked-by", "dep#20")  # still open
        self._park("app#3", "blocked-by", "dep#30")  # unreadable
        self._park("app#4", "owner")
        self._park("app#5", "umbrella")
        before = {ref: dict(row) for ref, row in self._rows().items()}

        out = self._run()

        rows = self._rows()
        self.assertEqual(rows["app#1"]["status"], "queued")
        self.assertNotIn("kind", rows["app#1"])
        self.assertNotIn("blocked_by", rows["app#1"])
        for ref in ("app#2", "app#3", "app#4", "app#5"):
            self.assertEqual(rows[ref], before[ref], ref)
        self.assertIn("DRAIN_UNBLOCKED=app#1 blocker=dep#10", out)
        self.assertEqual(out.count("DRAIN_UNBLOCKED"), 1)
        self.assertEqual(self._notes(), ["unblocked: app#1 (blocker dep#10 closed)"])

    def test_a_blocker_merged_in_the_plan_costs_no_forge_read(self) -> None:
        self._park("app#1", "blocked-by", "dep#10")
        chief_plan.update(self.plan, lambda doc: chief_plan.add_item(doc, "dep#10", "The blocker"))
        chief_plan.update(self.plan, lambda doc: chief_plan.set_item(doc, "dep#10", status="merged"))
        out = self._run()
        self.assertEqual(self._rows()["app#1"]["status"], "queued")
        self.assertIn("DRAIN_UNBLOCKED=app#1 blocker=dep#10", out)
        self.assertNotIn("dep#10", self.reads)

    def test_a_second_pass_changes_nothing(self) -> None:
        self.states["dep#10"] = _UNBLOCK_CLOSED
        self._park("app#1", "blocked-by", "dep#10")
        self._run()
        self.assertNotIn("DRAIN_UNBLOCKED", self._run())
        self.assertEqual(len(self._notes()), 1)

    def test_a_dry_run_previews_and_writes_nothing(self) -> None:
        self.states["dep#10"] = _UNBLOCK_CLOSED
        self._park("app#1", "blocked-by", "dep#10")
        out = self._run(dry_run=True)
        self.assertIn("DRAIN_WOULD_UNBLOCK=app#1 blocker=dep#10", out)
        self.assertEqual(self._rows()["app#1"]["status"], "parked")
        self.assertEqual(self._notes(), [])

    def test_slots_idle_and_startable_count_the_row_without_writing_it(self) -> None:
        self._park("app#1", "blocked-by", "dep#10")
        self.assertNotIn("reason=dispatchable-rows", self._run("slots-idle"))
        self.assertEqual(self._run("startable").strip(), "STARTABLE=no reason=rows-held queued=0")
        self.states["dep#10"] = _UNBLOCK_CLOSED
        self.assertIn("reason=dispatchable-rows", self._run("slots-idle"))
        self.assertEqual(self._run("startable").strip(), "STARTABLE=yes ref=app#1")
        self.assertEqual(self._rows()["app#1"]["status"], "parked")


if __name__ == "__main__":
    unittest.main()
