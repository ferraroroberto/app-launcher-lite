"""Lite's own `git` reads that `git_run.py` (a byte-identical port) does not carry."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from git_run import Unreadable, run_git


def current_branch(repo_path: Path, *, timeout: Optional[float] = None) -> str:
    """The checked-out branch of `repo_path`, `""` on a detached HEAD.

    `symbolic-ref --quiet --short HEAD` rather than `git branch`'s print-the-current-branch
    flag: that exists only from Git 2.22 and an older Git answers it with a
    usage error, which read as an unknown tree. `--quiet` makes a detached HEAD
    exit 1 with nothing on stderr; any other failure (not a repository, git
    missing) raises `Unreadable` instead of reading as a detached HEAD. A
    `timeout` raises `subprocess.TimeoutExpired`, as `run_git` does.
    """
    res = run_git(["-C", str(repo_path), "symbolic-ref", "--quiet", "--short", "HEAD"], timeout=timeout)
    if res.returncode == 0:
        return res.stdout.strip()
    detail = (res.stderr or "").strip().splitlines()
    if res.returncode == 1 and not detail:
        return ""
    raise Unreadable(
        f"git symbolic-ref HEAD failed (exit {res.returncode})" + (f": {detail[0]}" if detail else "")
    )
