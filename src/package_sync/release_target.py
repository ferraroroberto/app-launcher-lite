"""Which checkout and remotes the second git host uses: what Settings saved, else what is found.

One setting for the whole computer, covering every package released from the source. A value
left empty is detected: the checkout is the one project folder holding the release publisher, and
the second remote is the checkout's only remote besides the source. Detection that finds none or
several picks nothing and says why.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from src.git_utils import run_git
from src.package_sync.listing import rows
from src.scanner import scan_project_dirs
from src.webapp_config import WebappConfig

#: The package source's own release script, which Publish runs.
PUBLISHER = Path("scripts") / "tools" / "ratchets_release.py"


@dataclass(frozen=True)
class Detection:
    checkout: str  # empty when not known
    source: str
    second: str  # empty when not known
    remotes: Optional[List[str]]  # the checkout's; None when not read
    checkout_detected: bool
    second_detected: bool
    why: str  # why the checkout or the second remote is not known; empty when both are


def _find_checkout(cfg: WebappConfig) -> Tuple[str, str]:
    """``(checkout, why)``: looked for among the project folders and the local folders the pins name as source."""
    folders = [p.project_dir for p in scan_project_dirs(Path(cfg.projects_dir), list(cfg.projects_ignore))]
    folders += [Path(row.settings.source) for row in rows(cfg.projects_dir, cfg.projects_ignore)
                if row.settings.source]
    found = {f.resolve() for f in folders
             if f.is_absolute() and (f / ".git").is_dir() and (f / PUBLISHER).is_file()}
    if len(found) == 1:
        return str(found.pop()), ""
    if found:
        return "", f"{len(found)} folders on this computer hold the release publisher, so none is picked"
    return "", "no project folder on this computer holds the release publisher"


def _remotes_of(checkout: str) -> Optional[List[str]]:
    """The checkout's git remotes; None when they could not be read."""
    path = Path(checkout)
    if not checkout or not (path / ".git").exists():
        return None
    out = run_git(path, ["remote"])
    return None if out is None else out.split()


def _other_remote(source: str, remotes: Optional[List[str]]) -> Tuple[str, str]:
    """``(second, why)``: the only remote besides ``source``."""
    if remotes is None:
        return "", "the checkout's git remotes could not be read"
    if source not in remotes:
        return "", f"the checkout has no remote named {source}"
    others = [name for name in remotes if name != source]
    if len(others) == 1:
        return others[0], ""
    if others:
        return "", f"the checkout has {len(others)} remotes besides {source}, so none is picked"
    return "", f"the checkout has no remote besides {source}"


def detect(cfg: WebappConfig) -> Detection:
    """The effective checkout and remotes. Reads the disk and runs git, so not on the event loop."""
    saved, second = cfg.release_checkout.strip(), cfg.release_second_remote.strip()
    source = cfg.release_source_remote.strip() or "origin"
    checkout, why = (saved, "") if saved else _find_checkout(cfg)
    remotes = _remotes_of(checkout)
    found = ""
    if not second and checkout:
        found, why = _other_remote(source, remotes)
    return Detection(
        checkout=checkout, source=source, second=second or found, remotes=remotes,
        checkout_detected=bool(checkout) and not saved, second_detected=bool(found), why=why,
    )
