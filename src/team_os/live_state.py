"""Whether a captured conversation has a live launcher session, and what it is doing.

The history list draws one mark per row from :class:`LiveState`. A session is
attached to a conversation by the id it was launched with (``--resume <id>`` or
``--session-id <id>`` in its flags) and by the id the Board's claim walk assigns
it from the hook state row, so a session that moved through ``/resume`` or
``/clear`` is found too. What it is doing is its Board card status, so Team OS
and the Board never disagree about a session.
"""

from __future__ import annotations

import logging
import re
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src import board
from src.board.cards import card_status
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

_LAUNCHED_ID_RE = re.compile(r"--(?:resume|session-id)[= ]+([0-9A-Fa-f-]{36})")


class LiveState(StrEnum):
    """The mark on one conversation row."""

    #: A live session is attached and working.
    RUNNING = "running"
    #: A live session is attached and its turn is over: it waits for the owner.
    WAITING = "waiting"
    #: No live session is attached.
    NONE = "none"
    #: It could not be established. Never drawn as :attr:`NONE`.
    UNKNOWN = "unknown"


# A session on its own background task or an ordinary tool call is not waiting for the owner.
_WORKING = frozenset({card_status.WORKING, card_status.WAITING_ON_TASK, card_status.TOOL_PENDING})

Attached = Dict[str, List[Tuple[Dict[str, Any], Optional[str]]]]


def state_of(statuses: List[Optional[str]]) -> LiveState:
    """One conversation's state from its attached sessions' card statuses.

    A working session outranks one whose status is not known, which outranks a
    resting one.
    """
    if not statuses:
        return LiveState.NONE
    if any(status in _WORKING for status in statuses):
        return LiveState.RUNNING
    if any(status not in card_status.CARD_STATUSES or status == card_status.UNKNOWN
           for status in statuses):
        return LiveState.UNKNOWN
    return LiveState.WAITING


def attached_sessions(cfg: WebappConfig, sessions: List[Dict[str, Any]]) -> Tuple[Attached, bool]:
    """``({conversation id: [(session, card status)]}, complete)`` for the live sessions.

    ``complete`` is ``False`` when sessions are live and the hook state could
    not be read: any of them may hold a conversation its flags do not name.
    Blocking file IO: callers run it on a named pool.
    """
    alive = [s for s in sessions if s.get("alive", True)]
    if not alive:
        return {}, True
    state = board.read_sessions_state(Path(cfg.sessions_state_file))
    cards = {str(card.get("session_id")): card for card in board.merge_sessions(alive, state["rows"])}
    attached: Attached = {}
    for sess in alive:
        card = cards.get(str(sess.get("session_id"))) or {}
        ids = {found.lower() for found in _LAUNCHED_ID_RE.findall(str(sess.get("flags") or ""))}
        if card.get("state_sid"):
            ids.add(str(card["state_sid"]).lower())
        for conversation in ids:
            attached.setdefault(conversation, []).append((sess, card.get("status")))
    return attached, bool(state["available"])


def current_conversations(cfg: WebappConfig, sessions: List[Dict[str, Any]]) -> Dict[str, str]:
    """The conversation each live session is on now, by launcher session id.

    The hook state's id outranks the launch flags, which name the conversation a
    session started on; a session with neither is left out. Blocking file IO.
    """
    alive = [s for s in sessions if s.get("alive", True)]
    if not alive:
        return {}
    state = board.read_sessions_state(Path(cfg.sessions_state_file))
    cards = {str(c.get("session_id")): c for c in board.merge_sessions(alive, state["rows"])}
    found: Dict[str, str] = {}
    for sess in alive:
        session_id = str(sess.get("session_id"))
        launched = _LAUNCHED_ID_RE.findall(str(sess.get("flags") or ""))
        current = str((cards.get(session_id) or {}).get("state_sid") or "") or (launched[-1] if launched else "")
        if current:
            found[session_id] = current.lower()
    return found


def mark_live(
    cfg: WebappConfig, rows: List[Dict[str, Any]], sessions: Optional[List[Dict[str, Any]]],
    listed: Optional[Callable[[Dict[str, Any]], bool]] = None,
) -> None:
    """Set ``live`` on every row and drop its ``sid``, which never leaves the server.

    A ``running`` row also gets ``live_sessions``, the ids Stop may end: the
    attached sessions on that conversation now. A session that has moved to
    another one is left out, so Stop cannot end unrelated work.

    ``sessions`` is ``None`` when the session host could not be asked: every row
    is then ``unknown``. Blocking file IO: callers run it on a named pool.
    """
    attached: Attached = {}
    complete = False
    on_now: Dict[str, str] = {}
    if sessions is not None:
        try:
            attached, complete = attached_sessions(cfg, sessions)
            if attached:
                on_now = current_conversations(cfg, sessions)
        except (OSError, ValueError) as exc:
            logger.warning("⚠️ team os history: the live sessions are not readable (%s)", exc.__class__.__name__)
    for row in rows:
        conversation = str(row.pop("sid", "") or "").lower()
        owners = attached.get(conversation, [])
        state = state_of([status for _, status in owners])
        if state is LiveState.NONE and not complete:
            state = LiveState.UNKNOWN
        row["live"] = state.value
        if state is LiveState.RUNNING:
            ids = [str(sess.get("session_id")) for sess, _ in owners]
            row["live_sessions"] = [sid for sid in ids if on_now.get(sid) == conversation]
        # Held by a session the Live now group shows, so the list need not repeat it.
        row["live_now"] = bool(listed) and any(listed(sess) for sess, _ in owners)
