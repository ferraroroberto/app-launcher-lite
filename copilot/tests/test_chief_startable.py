"""`chief_ops.py startable`, the launcher fallback wake's read (stdlib unittest).

Run:  python -m unittest discover -s tests -v

The Board read and the issue read are fakes; the plan and drain's ledger are real
files in a temporary state folder, so the row rule under test is drain's own.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_lib"))

import chief_plan  # noqa: E402

from chief import drain, launcher  # noqa: E402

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
        self.board: object = {"columns": COLUMNS, "live_sessions": {"available": True}}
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


if __name__ == "__main__":
    unittest.main()
