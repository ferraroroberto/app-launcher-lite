"""Whether a repo may be moved now: a clean checkout on its base branch, no live session in it, nothing served from it.

Each check that cannot establish its fact skips the repo with that reason: an unreadable
branch, an unlisted session roster or no process table is never read as "nothing there".
A process counts as served from the checkout when its working folder or its program sits
inside it (a ``.venv`` Python, a node server, a tray). On macOS a framework Python re-runs
itself from the framework folder, so its program path leaves the checkout; its working
folder still names it.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from src.scanner import git_status

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover - psutil is a declared dependency
    psutil = None  # type: ignore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProcessRow:
    pid: int
    name: str
    cwd: str  # empty when it could not be read
    exe: str  # empty when it could not be read


def process_rows() -> Optional[List[ProcessRow]]:
    """Every process this user can read, or None when there is no process table to read."""
    if psutil is None:
        return None
    rows: List[ProcessRow] = []
    me = os.getpid()
    for proc in psutil.process_iter(["pid", "name", "exe", "cwd"]):
        info = proc.info
        if info.get("pid") == me:
            continue
        rows.append(ProcessRow(int(info.get("pid") or 0), str(info.get("name") or ""),
                               str(info.get("cwd") or ""), str(info.get("exe") or "")))
    return rows


def _inside(path: str, root: Path) -> bool:
    if not path:
        return False
    try:
        Path(path).resolve().relative_to(root)
        return True
    except (ValueError, OSError):
        return False


def served_from(root: Path, rows: Sequence[ProcessRow]) -> List[ProcessRow]:
    """The processes whose working folder or program is inside ``root``."""
    base = root.resolve()
    return [r for r in rows if _inside(r.cwd, base) or _inside(r.exe, base)]


def sessions_in(root: Path, sessions: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The live sessions whose project folder is ``root`` or inside it."""
    base = root.resolve()
    return [s for s in sessions if _inside(str(s.get("project_dir") or ""), base)]


def check(
    root: Path,
    base: str,
    sessions: Optional[Sequence[Dict[str, Any]]],
    processes: Callable[[], Optional[List[ProcessRow]]] = process_rows,
) -> Optional[str]:
    """Why ``root`` is skipped, or None when it may be moved. ``base`` empty: the repo's default branch."""
    status = git_status(root)
    if not status.is_git:
        return "not a git checkout that could be read"
    want = base or status.default_branch
    if not want:
        return "its default branch could not be read"
    if status.branch != want:
        return f"it is on {status.branch or 'a detached HEAD'}, not {want}"
    if status.dirty:
        return "it has uncommitted changes"
    if sessions is None:
        return "the live sessions could not be listed, so a session in it cannot be ruled out"
    live = sessions_in(root, sessions)
    if live:
        return f"a live session runs in it ({len(live)})"
    rows = processes()
    if rows is None:
        return "the running processes could not be read, so a service served from it cannot be ruled out"
    served = served_from(root, rows)
    if served:
        names = ", ".join(sorted({r.name or str(r.pid) for r in served}))
        logger.info("ℹ️ package sync: %s skipped, served by %s", root.name, names)
        return f"a running process is served from it ({names}); it is never restarted from here"
    return None
