"""Static gate: no code asks git for ``branch --show-current``.

That flag exists only from Git 2.22. An older Git answers it with a usage error, which the chief's
merge verification read as an unknown tree after every merge and held the queue on. The branch
comes from ``git_utils.current_branch`` (``src/``) or ``lite_git.current_branch`` (``copilot/``),
both ``symbolic-ref --quiet --short HEAD``.
"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
SCANNED_ROOTS = ("src", "app", "copilot", "scripts")
SCANNED_SUFFIXES = {".py", ".ps1", ".bat", ".cmd", ".sh", ".js", ".md"}
SKIPPED_DIRS = {"tests", "__pycache__", "node_modules", ".venv", ".git"}
NEEDLE = "--show-current"
# Vendored byte for byte from project-scaffolding, which the install-standard ratchet pins by hash;
# its own run only prints the branch in a report line. The fix belongs in the scaffold.
EXEMPT = {"src/installer_inplace.py"}


def _hits() -> set[str]:
    found: set[str] = set()
    for top in SCANNED_ROOTS:
        for folder, dirs, files in os.walk(PROJECT_ROOT / top):
            dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS]
            for name in files:
                path = Path(folder) / name
                if path.suffix not in SCANNED_SUFFIXES:
                    continue
                if NEEDLE in path.read_text(encoding="utf-8", errors="replace"):
                    found.add(path.relative_to(PROJECT_ROOT).as_posix())
    return found


def test_nothing_but_the_exempt_vendored_file_uses_show_current():
    unexpected = _hits() - EXEMPT
    assert not unexpected, (
        f"`{NEEDLE}` needs Git 2.22: use `git_utils.current_branch` (src/) or `lite_git.current_branch` "
        "(copilot/) -- " + ", ".join(sorted(unexpected))
    )


def test_every_exemption_still_needs_it():
    stale = EXEMPT - _hits()
    assert not stale, f"no longer uses `{NEEDLE}`, drop it from EXEMPT: {', '.join(sorted(stale))}"
