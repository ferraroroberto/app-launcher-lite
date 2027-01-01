"""`chief_ops.py queue` / `file-queue` / `plan tail`: placement, refusals and the one-filing rule.

Drives the real CLI against a temp state folder with every `glab` read and write faked.

Run:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills" / "_lib"))

import chief_ops  # noqa: E402
import chief_plan  # noqa: E402

from chief import file_queue, plan_gate  # noqa: E402

ISSUES = {
    ("app-a", 1): {"state": "OPEN", "title": "first"},
    ("app-b", 2): {"state": "OPEN", "title": "second"},
    ("app-a", 3): {"state": "CLOSED", "title": "done"},
    ("app-a", 4): {"state": "OPEN", "title": "a record", "labels": [{"name": "adr"}]},
    ("app-c", 77): {"state": "OPEN", "title": "freshly filed"},
    ("elsewhere", 5): {"state": "OPEN", "title": "not ours"},
}


def _state(repo, number, owner=None):
    found = ISSUES.get((repo, number))
    return {"labels": [], **found} if found else {"error": "no such issue"}


def _membership(repo):
    return repo != "elsewhere", "grp"


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.plan = self.root / "chief-plan.json"
        for patch in (
            mock.patch.dict(os.environ, {"COPILOT_HOOKS_STATE_DIR": str(self.root)}),
            mock.patch.object(file_queue.launcher, "fetch_issue_state", _state),
            mock.patch.object(file_queue.group_repos, "membership", _membership),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        # Three older rows: one with a long note, then a two-row tail chain.
        for ref, title, extra in (("app-z#10", "older", ["--note", "line one; " * 15]),
                                  ("app-t#20", "tail one", []), ("app-t#21", "tail two", [])):
            self.run_ops("plan", "--plan-file", str(self.plan), "add", ref, title, *extra)

    def run_ops(self, *argv: str) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("chief.plan_cli.group_repos.membership", _membership):
            code = chief_ops.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def queue(self, *argv: str) -> tuple:
        return self.run_ops("queue", *argv, "--plan-file", str(self.plan))

    def order(self) -> list:
        return [f"{row['repo']}{row['ref']}" for row in chief_plan.load(self.plan)["queue"]]


class PlacementTests(_Case):
    def test_back_without_an_anchor_is_the_end_and_each_row_is_briefed(self) -> None:
        code, out = self.queue("app-a#1", "app-b#2")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.order()[-2:], ["app-a#1", "app-b#2"])
        row = chief_plan.load(self.plan)["queue"][-2]
        self.assertEqual((row["after"], row["model"], "weight" in row), ("no-lane:app-a", "default", False))
        brief = Path(row["brief"]).read_text(encoding="utf-8")
        self.assertIn("Issue: app-a#1.", brief)
        self.assertNotIn("__", brief.split("## This run")[1])
        self.assertIn("No plan gate", plan_gate.with_plan_gate_stance(brief, False))
        self.assertIn("POSITION=4 of 5 queued", out)

    def test_back_goes_before_the_anchor_and_keeps_an_existing_brief(self) -> None:
        code, out = self.run_ops("plan", "--plan-file", str(self.plan), "tail", "app-t#20", "app-t#21")
        self.assertEqual((code, out.strip()), (0, "PLAN_TAIL=app-t#20 app-t#21"))
        brief = file_queue.brief_path("app-a", 1)
        brief.parent.mkdir()
        brief.write_text("hand written\n", encoding="utf-8")
        code, out = self.queue("app-a#1", "--weight", "heavy")
        self.assertEqual(self.order(), ["app-z#10", "app-a#1", "app-t#20", "app-t#21"], out)
        self.assertIn("source=existing", out)
        self.assertIn("weight=heavy", out)
        self.assertEqual(brief.read_text(encoding="utf-8"), "hand written\n")

    def test_the_anchor_holds_when_its_first_ref_has_left_the_queue(self) -> None:
        self.assertEqual(file_queue.back_index([{"repo": "app-t", "ref": "#21"}], ["app-t#20", "app-t#21"]), 0)

    def test_front_keeps_the_order_given(self) -> None:
        code, out = self.queue("app-b#2", "app-a#1", "--where", "front")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.order()[:2], ["app-b#2", "app-a#1"])


class RefusalTests(_Case):
    def test_only_the_good_ref_is_queued_and_each_refusal_says_why(self) -> None:
        code, out = self.queue("app-a#3", "app-a#9", "app-a#4", "app-z#10", "elsewhere#5", "app-a#1")
        self.assertEqual(code, 1, out)
        self.assertEqual(self.order()[3:], ["app-a#1"])
        for ref, reason in (("app-a#3", "issue-closed"), ("app-a#9", "issue-unread"), ("app-a#4", "record (adr)"),
                            ("app-z#10", "already-on-plan"), ("elsewhere#5", "outside-group")):
            self.assertIn(f"QUEUE_REFUSED={ref} reason={reason}", out)

    def test_an_unreadable_anchor_queues_nothing(self) -> None:
        (self.root / file_queue.TAIL_FILENAME).write_text("{not json", encoding="utf-8")
        before = self.order()
        code, out = self.queue("app-b#2")
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.order(), before)
        self.assertIn("tail anchor unknown", out)


class FileQueueTests(_Case):
    def setUp(self) -> None:
        super().setUp()
        self.creates = []
        self.body = self.root / "body.md"
        self.body.write_text("why\n", encoding="utf-8")

        def glab(args, host="", **_kw):
            if args[:2] == ["api", "user"]:
                return subprocess.CompletedProcess(args, 0, '{"username": "me"}', "")
            self.creates.append(args)
            return subprocess.CompletedProcess(args, 0, "https://gitlab.com/grp/app-c/-/work_items/77\n", "")

        for patch in (mock.patch.object(file_queue.launcher, "run_glab", glab),
                      mock.patch.object(file_queue.launcher, "resolve_owner", lambda *_a: ("grp", "")),
                      mock.patch.object(file_queue.gitlab_namespace, "resolve_host", lambda *_a: "")):
            patch.start()
            self.addCleanup(patch.stop)

    def file(self, *extra: str) -> tuple:
        return self.run_ops("file-queue", "app-c", "--title", "t", "--body-file", str(self.body), "--label",
                            "enhancement", "--model", "gpt-x", "--plan-file", str(self.plan), *extra)

    def test_one_command_files_briefs_queues_and_places(self) -> None:
        extra = self.root / "extra.md"
        extra.write_text("Only the settings page.\n", encoding="utf-8")
        code, out = self.file("--brief-extra", str(extra), "--where", "front")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.order()[0], "app-c#77")
        self.assertIn("ISSUE=app-c#77", out)
        self.assertIn("POSITION=1 of", out)
        self.assertIn("enhancement", self.creates[0])
        self.assertIn("me", self.creates[0])
        self.assertIn("Only the settings page.", file_queue.brief_path("app-c", 77).read_text(encoding="utf-8"))

    def test_only_files_without_queueing(self) -> None:
        before = self.order()
        code, out = self.file("--where", "only")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.order(), before)
        self.assertIn("PLAN=not-queued", out)

    def test_a_queue_that_fails_after_filing_says_how_to_retry(self) -> None:
        self.file()
        code, out = self.file()
        self.assertEqual(code, 1, out)
        self.assertIn("TRY=chief_ops.py queue app-c#77", out)

    def test_nothing_is_filed_when_the_queue_step_is_bound_to_refuse(self) -> None:
        (self.root / file_queue.TAIL_FILENAME).write_text("[]", encoding="utf-8")
        code, out = self.file()
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.creates, [])


if __name__ == "__main__":
    unittest.main()
