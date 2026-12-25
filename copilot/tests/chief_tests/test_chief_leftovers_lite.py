"""`chief_ops.py leftovers` end to end: real worktrees in a throwaway root (stdlib unittest).

Run:  python -m unittest discover -s tests -v

The verb removes folders with nobody watching, so it is driven as the launcher
drives it: a child process, its own state folder, a repo with no reachable forge.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[2] / "skills" / "_lib"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.test",
         "-c", "core.hooksPath=no-hooks", "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, timeout=60, creationflags=NO_WINDOW,
    )


class LeftoversTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repos"
        self.state = Path(tmp.name) / "state"
        self.state.mkdir()
        primary = self.root / "demo-lite"
        primary.mkdir(parents=True)
        _git(primary, "init", "-b", "main")
        (primary / "a.txt").write_text("one")
        _git(primary, "add", "a.txt")
        _git(primary, "commit", "-m", "first")
        # An origin whose URL names no project: no issue read leaves the machine.
        _git(primary, "remote", "add", "origin", "../nowhere.git")
        _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.done, self.work, self.held = (self.root / f"demo-lite-wt-{n}" for n in (1, 2, 3))
        for number, tree in enumerate((self.done, self.work, self.held), start=1):
            _git(primary, "worktree", "add", str(tree), "-b", f"feat/{number}")
        (self.work / "notes.txt").write_text("not committed")
        old = time.time() - 3600  # past the grace a fresh tree gets
        for tree in (self.done, self.work, self.held):
            os.utime(tree / ".git", (old, old))

    def run_verb(self, *args: str, sessions: object = None) -> dict:
        env = {**os.environ, "COPILOT_HOOKS_STATE_DIR": str(self.state), "PYTHONUTF8": "1"}
        proc = subprocess.run(
            [sys.executable, str(LIB / "chief_ops.py"), "leftovers", *args],
            input=json.dumps({"sessions": sessions}), capture_output=True, text=True,
            encoding="utf-8", timeout=180, creationflags=NO_WINDOW, env=env,
        )
        self.assertTrue(proc.stdout.strip(), proc.stderr)
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def live(self) -> list:
        return [{"session_id": "s1", "alive": True, "project_dir": str(self.held)}]

    def apply(self, sessions: object) -> dict:
        answer = self.run_verb("--root", str(self.root), "--apply", sessions=sessions)
        self.assertTrue(answer["ok"], answer)
        return {row["name"]: row for row in answer["findings"]}

    def test_apply_removes_only_the_finished_tree(self) -> None:
        rows = self.apply(self.live())
        self.assertFalse(self.done.exists())
        self.assertEqual(rows["demo-lite-wt-1"]["outcome"], "REMOVED")
        self.assertEqual((rows["demo-lite-wt-2"]["cls"], rows["demo-lite-wt-2"]["number"]), ("has-work", 2))
        self.assertEqual(rows["demo-lite-wt-2"]["issue"], "unknown")
        self.assertEqual(rows["demo-lite-wt-3"]["cls"], "in-use")
        self.assertTrue((self.work / "notes.txt").is_file())
        self.assertTrue(self.held.is_dir())

    def test_apply_never_removes_a_kept_tree(self) -> None:
        asked = json.dumps({"sessions": [], "keep": [str(self.done)]})
        proc = subprocess.run(
            [sys.executable, str(LIB / "chief_ops.py"), "leftovers", "--root", str(self.root), "--apply"],
            input=asked, capture_output=True, text=True, encoding="utf-8", timeout=180,
            creationflags=NO_WINDOW,
            env={**os.environ, "COPILOT_HOOKS_STATE_DIR": str(self.state), "PYTHONUTF8": "1"},
        )
        self.assertTrue(json.loads(proc.stdout.strip().splitlines()[-1])["ok"], proc.stderr)
        self.assertTrue(self.done.is_dir())

    def test_unread_sessions_remove_nothing(self) -> None:
        rows = self.apply(None)
        self.assertEqual(rows["demo-lite-wt-1"]["cls"], "unknown")
        self.assertTrue(self.done.is_dir())

    def test_an_unreadable_state_file_fails_the_whole_call(self) -> None:
        (self.state / "chief-managed.json").write_text("{not json")
        answer = self.run_verb("--root", str(self.root), "--apply", sessions=[])
        self.assertFalse(answer["ok"])
        self.assertIn("chief-managed.json", answer["error"])
        self.assertTrue(self.done.is_dir())

    def test_check_says_what_holds_a_tree(self) -> None:
        self.assertIn("In use", self.run_verb("--check", str(self.held), sessions=self.live())["held"])
        self.assertIsNone(self.run_verb("--check", str(self.work), sessions=self.live())["held"])
        self.assertIn("Can't tell", self.run_verb("--check", str(self.work))["held"])


if __name__ == "__main__":
    unittest.main()
