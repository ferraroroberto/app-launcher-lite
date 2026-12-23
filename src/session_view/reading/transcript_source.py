"""Which event log a live session's transcript is read from, and why.

A link names a log: the hook row's recorded path, the folder the row's key
names, the conversation a ``--resume <id>`` launch asked for, or the
filesystem correlation of :mod:`src.session_view.reading.transcript_locate`. A log
nobody has said anything in is the folder a launch leaves behind when a
conversation is picked after it, so whichever link named it, the conversation
the same Copilot process opened later is read instead.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from src.session_view.conversation import copilot_reopen
from src.session_view.reading import transcript_locate

logger = logging.getLogger(__name__)

# ``--resume`` alone opens Copilot's picker; with a value it names one
# conversation. The value is optional, so a following flag is not one.
_RESUME_RE = re.compile(r"(?:^|\s)--resume(?:(?:=|\s+)([A-Za-z0-9][A-Za-z0-9-]*))?(?=\s|$)")

# What each session's transcript last resolved to, so the line is logged when
# the answer is new and not on every live tick.
_LOGGED: Dict[str, Tuple[str, str, str]] = {}
_LOGGED_MAX = 512


@dataclass(frozen=True)
class Source:
    """The log to read (``None`` for none), the link that named it, and the
    link that failed when there is none."""

    path: Optional[Path]
    via: str
    missing: str = ""


def resolve(
    session: Dict[str, Any], row: Optional[Dict[str, Any]], row_sid: Optional[str] = None,
    miss_ttl_s: Optional[float] = None,
) -> Source:
    """The log of this live session, each link tried in turn because any one
    can be missing: only agentStop records a path, a recorded file can move,
    and a resumed folder predates the launch window. Only the last link, and
    following a picked conversation, list the session-state folder."""
    source = _resolve(session, row, row_sid, miss_ttl_s)
    _log_once(str(session.get("session_id") or ""), source)
    return source


def _resolve(
    session: Dict[str, Any], row: Optional[Dict[str, Any]], row_sid: Optional[str],
    miss_ttl_s: Optional[float],
) -> Source:
    resumes, resumed_id = resume_of(session)
    own, via = _named_log(row, row_sid, resumed_id)
    if own is None:
        path, via = transcript_locate.find_copilot_transcript(session, miss_ttl_s=miss_ttl_s), "correlation"
    else:
        path = transcript_locate.follow_picked(session, own, miss_ttl_s=miss_ttl_s)
        if path != own:
            via += ", then the conversation picked after it"
    if path is None or not path.is_file():
        return Source(None, via, _missing_link(row, row_sid, resumed_id))
    if (
        resumes and not resumed_id and copilot_reopen.holds_no_turn(path)
        and transcript_locate.is_launch_folder(session, path.parent)
    ):
        # The picker left this folder behind and nothing ties the process to
        # the conversation it opened: an empty page would hide its history.
        return Source(None, via, "resume_not_followed")
    return Source(path, via)


def _named_log(
    row: Optional[Dict[str, Any]], row_sid: Optional[str], resumed_id: str,
) -> Tuple[Optional[Path], str]:
    """The first log the row or the launch line names that is on disk."""
    raw = (row or {}).get("transcript_path")
    if raw and Path(str(raw)).is_file():
        return Path(str(raw)), "recorded"
    by_id = transcript_locate.copilot_events_for_id(row_sid)
    if by_id is not None:
        return by_id, "id"
    return transcript_locate.copilot_events_for_id(resumed_id), "resume id"


def resume_of(session: Dict[str, Any]) -> Tuple[bool, str]:
    """``(launched with --resume, the conversation id it named or "")``."""
    match = _RESUME_RE.search(str(session.get("flags") or ""))
    return match is not None, (match.group(1) or "") if match else ""


def _missing_link(row: Optional[Dict[str, Any]], row_sid: Optional[str], resumed_id: str) -> str:
    """Which link failed for an unresolved session, for the reader and the log."""
    if (row or {}).get("transcript_path"):
        return "recorded_file_gone"
    if resumed_id:
        return "resumed_log_missing"
    return "no_path_recorded" if row_sid else "no_hook_row"


def _log_once(sid: str, source: Source) -> None:
    folder = source.path.parent.name if source.path is not None else ""
    answer = (source.via, folder, source.missing)
    if _LOGGED.get(sid) == answer:
        return
    if len(_LOGGED) >= _LOGGED_MAX:
        _LOGGED.clear()
    _LOGGED[sid] = answer
    if source.path is not None:
        logger.info("ℹ️ transcript %s resolved via %s -> %s", sid[:8], source.via, folder[:8])
    else:
        logger.info("ℹ️ transcript %s unresolved: %s (last link tried: %s)", sid[:8], source.missing, source.via)
