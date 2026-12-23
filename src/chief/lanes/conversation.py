"""Which Copilot conversation a live chief is holding.

A live PTY's own id is the session-host's. Copilot resumes by the name of the
conversation's folder, and the hook row's key is not always that: a sub-agent's
event carries its own id, and the row can be missing. So the id is taken from
the event log the transcript resolver names, which exists on disk.
"""

from __future__ import annotations

from typing import Any, Dict, List

from src import board
from src.session_view.reading import transcript_locate, transcript_source


def live_conversation(
    live: List[Dict[str, Any]], state_rows: Dict[str, Any], session: Dict[str, Any],
) -> str:
    """The conversation id of one live session, ``""`` when nothing names it.

    Read it before the session is stopped: an ended Copilot drops the process
    locks and the row this reads. Blocking file IO, so off the event loop.
    An id with no folder is still answered, so the caller can name it.
    """
    sid = str(session.get("session_id") or "")
    row = board.state_row_for_session(live, state_rows, sid)
    key = board.state_sid_for_session(live, state_rows, sid)
    log = transcript_source.resolve(session, row, key).path
    if log is not None and transcript_locate.copilot_events_for_id(log.parent.name) == log:
        return log.parent.name
    return transcript_locate.conversation_id(key or "", (row or {}).get("transcript_path"))
