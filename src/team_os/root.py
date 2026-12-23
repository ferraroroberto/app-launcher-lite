"""Which folders the Team OS root may be set to.

The root is where the tab reads skills and where its sessions start, so a write
that repoints it redirects both. It is therefore not a field of the broad
``POST /api/config``: ``POST /api/settings/team-os-root`` takes it, behind the
PC-or-tailnet gate, and accepts only a folder inside one of :func:`approved_roots`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List

from src import fleet_paths
from src.session_view.files.outbox import is_inside
from src.webapp_config import PROJECT_ROOT

# Extra approved roots, os.pathsep-separated, read from the process environment: it is set by whoever
# starts the app (an install with its checkout elsewhere, the e2e suite's temp tree), never by a request or a config write.
APPROVED_ROOTS_ENV = "TEAM_OS_APPROVED_ROOTS"


class RootRefusal(ValueError):
    """The folder cannot be the Team OS root; the message says why."""


def approved_roots() -> List[Path]:
    """The canonical folders a Team OS root may sit under: the fleet root, this repo's parent and ``APPROVED_ROOTS_ENV``.

    None is a setting, so a config write cannot widen the list it is checked against.
    """
    found = [PROJECT_ROOT.parent]
    found += [Path(part) for part in os.environ.get(APPROVED_ROOTS_ENV, "").split(os.pathsep) if part.strip()]
    answer = fleet_paths.fleet_root()
    if answer.path is not None:
        found.append(answer.path)
    roots: List[Path] = []
    for root in found:
        try:
            canonical = root.resolve(strict=True)
        except OSError:
            continue
        if canonical not in roots:
            roots.append(canonical)
    return roots


def checked_team_os_root(raw: object) -> str:
    """``raw`` as the folder to save, or a :class:`RootRefusal` naming the fault.

    The folder is judged by where it resolves to, so a link or ``..`` inside an
    approved root cannot lead out of it. What is saved is the path as typed
    (trimmed, Explorer's quotes dropped): the tab shows the owner's own spelling.
    """
    if not isinstance(raw, str):
        raise RootRefusal("team_os_dir must be a folder path")
    typed = raw.strip().strip('"').strip()
    if not typed:
        raise RootRefusal("Enter a folder path.")
    if typed.startswith(("\\\\", "//")):
        raise RootRefusal(f"{typed}: network and device paths are not accepted.")
    folder = Path(typed).expanduser()
    if not folder.is_absolute():
        raise RootRefusal(f"{typed}: give the full path of the folder.")
    try:
        canonical = folder.resolve(strict=True)
    except OSError:
        raise RootRefusal(f"{typed}: that folder does not exist.") from None
    if not canonical.is_dir():
        raise RootRefusal(f"{typed}: that is a file, not a folder.")
    roots = approved_roots()
    if not any(canonical != root and is_inside(canonical, root) for root in roots):
        where = " or ".join(str(root) for root in roots)
        raise RootRefusal(f"{typed}: the Team OS folder must be a folder inside {where}.")
    return typed
