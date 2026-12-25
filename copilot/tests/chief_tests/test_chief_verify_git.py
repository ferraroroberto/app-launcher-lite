"""`chief_ops.py verify` and the branch helper on a Git older than 2.22 (no `branch` print-current flag).

Run:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills" / "_lib"))

import git_run  # noqa: E402
import lite_git  # noqa: E402

from chief import lite_verify  # noqa: E402

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _glab_merged(args):
    return subprocess.CompletedProcess(args, 0, stdout='[{"iid": 1, "state": "merged"}]', stderr="")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=30,
                   creationflags=NO_WINDOW)


class CurrentBranchTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "demo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        # Identity and an empty hooks path per command, so a user-level hook cannot reach a throwaway repo.
        commit = ["-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "core.hooksPath=NUL"]
        _git(self.repo, *commit, "commit", "-q", "--allow-empty", "-m", "x")
        _git(self.repo, "checkout", "-q", "-b", "feat/1-x")

    def test_names_the_branch_and_is_empty_when_detached(self) -> None:
        self.assertEqual(lite_git.current_branch(self.repo), "feat/1-x")
        _git(self.repo, "checkout", "-q", "--detach")
        self.assertEqual(lite_git.current_branch(self.repo), "")

    def test_a_folder_that_is_no_repository_is_unreadable_not_detached(self) -> None:
        with tempfile.TemporaryDirectory() as bare:
            with self.assertRaises(git_run.Unreadable):
                lite_git.current_branch(Path(bare))

    def test_verify_merged_still_gives_a_verdict_on_a_git_without_the_flag(self) -> None:
        real = git_run.run_git

        def git_before_2_22(args, **kw):
            if "--show-current" in args:
                return subprocess.CompletedProcess(args, 129, stdout="", stderr="error: unknown option `show-current'\n")
            return real(args, **kw)

        _git(self.repo, "checkout", "-q", "main")
        args = SimpleNamespace(repo=str(self.repo), expect="merged", branch="feat/1-x", default_branch="main",
                               owner="me", project=None)
        with mock.patch.object(git_run, "run_git", git_before_2_22), \
                mock.patch.object(lite_verify, "run_git", git_before_2_22):
            self.assertEqual(lite_verify.run_verify(args, _glab_merged), ("CLEAN", "main", None))


if __name__ == "__main__":
    unittest.main()
