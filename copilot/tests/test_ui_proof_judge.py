"""Tests for `ui_proof judge` and the refusal `chief_ops.py merge` reads from its record.

Run:  python -m unittest discover -s tests -v

The launcher route and GitLab are fakes; the repo, its worktree and the `.proof/`
store are real, and the launcher's own reader says what the route could see.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

COPILOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COPILOT / "skills" / "_lib"))
sys.path.insert(0, str(COPILOT.parent))

import gitlab_namespace  # noqa: E402
import lite_webapp  # noqa: E402
from test_ui_proof import FakeGlab, ProofTestCase, git  # noqa: E402
from ui_proof import cli, judge  # noqa: E402

from chief import launcher, lite_merge  # noqa: E402
from src.board.proof import proof_reports  # noqa: E402

OK = {"state": "ok", "verdict": {"state": "ok"}}
DOUBT = {"state": "doubt", "verdict": {"state": "doubt", "doubts": ["the Save button reads S…"]}}


class JudgeTestCase(ProofTestCase):
    def setUp(self) -> None:
        super().setUp()
        for patcher in (mock.patch.dict(os.environ, {"COPILOT_HOOKS_STATE_DIR": str(self.tmp / "state")}),
                        mock.patch.object(launcher, "REPOS_ROOT", self.projects),
                        mock.patch.object(gitlab_namespace, "resolve_host", return_value="")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.description = "Closes #7"

    def built(self, repo=None, what: str = "the chip") -> None:
        glab = FakeGlab(self.description)
        self.capture("after", repo)
        code, out = self.build(glab, "--issue", "7", "--criterion", f"board.done={what}", repo=repo)
        self.assertEqual(code, 0, out)
        self.description = glab.description

    def judged(self, reply, repo=None, *extra: str) -> tuple:
        ask = reply if reply is None or callable(reply) else lambda *_: reply
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["judge", str(repo or self.repo), "--mr", "21", *extra], ask=ask)
        return code, out.getvalue()

    def merged(self, branch: str = "feat/7-x", state: str = "opened") -> tuple:
        """`(exit, output, whether glab was asked to merge)`."""
        asked = []

        def glab(args: list) -> subprocess.CompletedProcess:
            if args[:2] == ["mr", "merge"]:
                asked.append(args)
            body = json.dumps({"iid": 21, "state": "merged" if asked else state, "description": self.description})
            return subprocess.CompletedProcess(args, 0, stdout=body, stderr="")

        args = SimpleNamespace(ref="demo-project#7", branch=branch, ask=True, owner="me", project=None,
                               plan_file=None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lite_merge.cmd_merge(args, glab)
        return code, out.getvalue(), bool(asked)


class PublishTests(JudgeTestCase):
    def test_a_worktree_page_is_in_the_primary_before_the_route_is_called(self) -> None:
        worktree = self.projects / "demo-project-wt-7"
        git(self.repo, "worktree", "add", "-q", "-b", "feat/7-wt", str(worktree))
        self.built(worktree)
        self.assertIsNone(self.stored())
        calls = []

        def route(base_url, path, method="GET", body=None, timeout=10.0):
            page = proof_reports.report_path("demo-project", 21, str(self.projects))
            calls.append((path, method, body, timeout, page is not None))
            return OK

        with mock.patch.object(lite_webapp, "request", route):
            code, out = self.judged(None, worktree)
        self.assertEqual(code, 0, out)
        ((path, method, body, timeout, readable),) = calls
        self.assertEqual((path, method, body), ("/api/board/proof/demo-project/21/judge", "POST", {"issue": 7}))
        self.assertGreater(timeout, 300)
        self.assertTrue(readable, "the launcher could not have read the page when it was asked")
        self.assertIn("JUDGE=ok", out)
        # The verdict counts from the lane's worktree and from the primary, run from anywhere.
        self.assertTrue((self.repo / ".proof" / "21" / "judge.json").is_file())
        code, out, asked = self.merged("feat/7-wt")
        self.assertEqual((code, asked), (0, True), out)
        self.assertIn("JUDGE=ok", out)


class MergeGateTests(JudgeTestCase):
    def test_no_verdict_and_an_open_doubt_refuse_and_a_rebuilt_page_needs_judging_again(self) -> None:
        self.built()
        code, out, asked = self.merged()
        self.assertEqual((code, asked), (1, False), out)
        self.assertIn("MERGE=refused mr=!21 reason=judge-not-run", out)

        self.assertEqual(self.judged(DOUBT)[0], 1)
        code, out, asked = self.merged()
        self.assertEqual((code, asked), (1, False), out)
        self.assertIn("reason=judge-doubt\nJUDGE=doubt\nJUDGE_ROUNDS=1/3\nDOUBT=the Save button reads S…", out)
        self.assertNotIn("MERGE_ASKED", out)

        self.assertEqual(self.judged(OK)[0], 0)
        self.assertTrue(self.merged()[2])
        self.built(what="the chip, fixed")
        code, out, asked = self.merged()
        self.assertEqual((code, asked), (1, False), out)
        self.assertIn("JUDGE_REASON=the page changed since it was judged", out)

    def test_not_judged_merges_as_itself(self) -> None:
        self.built()

        def down(*_):
            raise urllib.error.URLError("refused")

        code, out = self.judged(down)
        self.assertEqual(code, 0, out)
        code, out, asked = self.merged()
        self.assertEqual((code, asked), (0, True), out)
        self.assertIn("MERGE=merged", out)
        self.assertIn("JUDGE=not_judged\nJUDGE_REASON=the launcher gave no verdict (URLError)", out)
        self.assertNotIn("JUDGE=ok", out)

    def test_the_third_doubt_round_merges_with_the_doubt_shown(self) -> None:
        self.built()
        self.assertEqual([self.judged(DOUBT)[0] for _ in range(3)], [1, 1, 0])
        code, out, asked = self.merged()
        self.assertEqual((code, asked), (0, True), out)
        self.assertIn("JUDGE=doubt-unresolved\nJUDGE_ROUNDS=3/3\nDOUBT=", out)

    def test_a_dispute_needs_evidence_and_a_doubt_to_dispute(self) -> None:
        self.built()
        self.assertEqual(self.judged(None, None, "--dispute", "scrollWidth 90 == clientWidth 90")[0], 2)
        self.judged(DOUBT)
        self.assertEqual(self.judged(None, None, "--dispute", "  ")[0], 2)
        self.assertFalse(self.merged()[2])
        self.assertEqual(self.judged(None, None, "--dispute", "scrollWidth 90 == clientWidth 90")[0], 0)
        code, out, asked = self.merged()
        self.assertEqual((code, asked), (0, True), out)
        self.assertIn("JUDGE=disputed\nJUDGE_EVIDENCE=scrollWidth 90 == clientWidth 90", out)

    def test_what_cannot_be_read_is_unknown_and_does_not_merge(self) -> None:
        self.built()
        self.judged(OK)
        (self.repo / ".proof" / "21" / "judge.json").write_text("{", encoding="utf-8")
        code, out, asked = self.merged()
        self.assertEqual((code, asked), (1, False), out)
        self.assertIn("MERGE=unknown mr=!21 reason=judge-record-unreadable", out)
        (self.repo / ".proof" / "21" / "index.html").unlink()
        code, out, asked = self.merged()
        self.assertEqual((code, asked), (1, False), out)
        self.assertIn("declares VISUAL_PROOF=fresh and no .proof/21/index.html", out)

    def test_a_request_with_no_page_to_judge_merges_without_one(self) -> None:
        for description in ("VISUAL_PROOF=n/a\n\nCloses #7", "Closes #7"):
            self.description = description
            code, out, asked = self.merged()
            self.assertEqual((code, asked, "JUDGE=" in out), (0, True, False), out)
        self.description = "VISUAL_PROOF=missing\n\nCloses #7"
        code, out, asked = self.merged()
        self.assertEqual((code, asked), (0, True), out)
        self.assertIn("JUDGE=no_page", out)

    def test_a_page_that_never_got_published_is_not_judged(self) -> None:
        self.built()
        with mock.patch.object(judge.store, "publish", return_value=(False, "PUBLISHED=none reason=x")):
            code, out = self.judged(lambda *_: self.fail("the route was called"))
        self.assertEqual(code, 2, out)
        self.assertFalse((self.repo / ".proof" / "21" / "judge.json").exists())


if __name__ == "__main__":
    unittest.main()
