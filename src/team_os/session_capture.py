"""Which saved capture a running session's conversation is, for Live now's Pin.

The capture pipeline's digest lags a running session, so the captures themselves
are read: a capture's head names its session id, and a match is confirmed by
the history source the list reads, so a pin lands on the row that list shows.
Blocking file IO.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Iterator, Set, Tuple

from src.skill_repo import copilot_history  # noqa: F401  (registers the "copilot" source)
from src.skill_repo.history import open_source
from src.skill_repo.skills import scan_skills
from src.team_os.history import capture_files
from src.team_os.sources import SkillSource, resolve_sources
from src.webapp_config import WebappConfig

Capture = Tuple[SkillSource, str, Path]  # source, skill folder id, capture file

# The identity header sits in a capture's first lines.
_HEAD_BYTES = 16 * 1024
_HEAD_SID_RE = re.compile(rb'sid="([0-9A-Za-z-]+)"')

# The ids a capture's head names as of one mtime, and the capture found for a
# session id: the live list is polled, so neither is read again while its file stands.
_heads: Dict[Path, Tuple[int, Set[str]]] = {}
_found: Dict[Tuple[Tuple[SkillSource, ...], str], Capture] = {}


def _captures(sources: Tuple[SkillSource, ...]) -> Iterator[Capture]:
    for source in sources:
        for skill in scan_skills(Path(source.skills_dir), source.repo.skill_subdirs):
            for path in capture_files(skill.skill_dir.resolve(), strict=True) or []:
                yield source, skill.id, path


def _head_sids(path: Path, stamp: int) -> Set[str]:
    cached = _heads.get(path)
    if cached is None or cached[0] != stamp:
        with path.open("rb") as handle:
            head = handle.read(_HEAD_BYTES)
        cached = _heads[path] = (stamp, {sid.decode().lower() for sid in _HEAD_SID_RE.findall(head)})
    return cached[1]


def saved_captures(cfg: WebappConfig, sids: Set[str]) -> Dict[str, Capture]:
    """The capture of each of ``sids`` (lower case) that is already saved.

    A missing id means no capture names that conversation; the newest capture
    wins when several do. Raises ``OSError`` when that could not be established,
    which a caller must not read as "not saved".
    """
    sources = tuple(resolve_sources(cfg))
    found = {
        sid: _found[sources, sid] for sid in sids
        if (sources, sid) in _found and _found[sources, sid][2].is_file()
    }
    missing = sids - found.keys()
    if not missing:
        return found
    newest: Dict[str, int] = {}
    for source, skill_id, path in _captures(sources):
        stamp = path.stat().st_mtime_ns
        if not _head_sids(path, stamp) & missing:
            continue
        # The head may quote another id in its body: the library's header parser decides.
        sid = str(open_source("copilot").read([path])[0].get("sid") or "").lower()
        if sid in missing and stamp >= newest.get(sid, 0):
            newest[sid] = stamp
            found[sid] = _found[sources, sid] = (source, skill_id, path)
    return found
