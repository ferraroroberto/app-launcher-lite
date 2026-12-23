"""The ``#resume/<conversation-id>`` deep link's server half.

Another fleet app links to a Copilot conversation by its id alone. The page
asks ``GET /api/claude-code/resolve-conversation/{id}`` once: which Coding
project the conversation belongs to, and which live session, if any, already
runs it. A live one is opened as it is; only a conversation with no live
session is launched (``POST /api/apps/{app_id}/launch`` with ``resume_id``),
and that launch re-checks under :func:`conversation_launch_lock` so two clicks
never start two sessions on one conversation.

Passkey-gated like every session open (``src.middleware.routes``): the answer
names a live session and a project, and the link itself carries no token.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, Request

from app.webapp.route_pools import SESSION_FILES, run_on
from app.webapp.routers.board.board_spawn import read_live_sessions
from src import agents, board
from src.chief.lanes.conversation import live_conversation
from src.registry import AppEntry, live_claude_code_entries
from src.session_view.conversation import conversation_link
from src.session_view.files.directory_names import canonical_dir
from src.session_view.reading.transcript_source import resume_of
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()

# One lock per conversation id, held from the live check to the spawn, so two
# launches of one conversation run one after the other and the second finds
# the first's session. Ids are few and the locks tiny, so none is evicted.
_LAUNCH_LOCKS: Dict[str, asyncio.Lock] = {}


def conversation_launch_lock(conversation_id: str) -> asyncio.Lock:
    """The lock that serializes launches of ``conversation_id``."""
    return _LAUNCH_LOCKS.setdefault(conversation_id, asyncio.Lock())


def _ms(since: float) -> int:
    return round((time.perf_counter() - since) * 1000)


def _match_live(
    conversation_id: str, folder: Path, dirs: List[str],
    live: List[Dict[str, Any]], rows: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """``(session, busy)``: the alive Copilot session whose conversation is
    ``conversation_id``, and whether a running Copilot process holds it when
    no session can be named.

    Only sessions in one of ``dirs`` (the folder the conversation ran in and
    its project's) are read, since a conversation runs in its folder. A
    session is on the conversation when its ``--resume <id>`` launch flags
    name it (true before its first prompt, when nothing on disk names it
    yet) or its event log is that conversation's. A session neither names
    (two launched in one folder at once, with no hook row) is found through
    the process locks in the conversation's folder, paired by start time; one
    it cannot pair leaves the conversation ``busy``, which a launch refuses.
    """
    wanted = {canonical_dir(d) for d in dirs if d}
    copilot = [
        s for s in live
        if s.get("alive") and agents.agent_of(s) == "copilot"
        and (not wanted or canonical_dir(s.get("project_dir")) in wanted)
    ]
    for session in copilot:
        if resume_of(session)[1].lower() == conversation_id:
            return session, False
    for session in copilot:
        if live_conversation(live, rows, session).lower() == conversation_id:
            return session, False
    holders = conversation_link.holder_starts(folder)
    for started in holders.values():
        paired = conversation_link.pair_with_session(started, copilot)
        if paired is not None:
            return paired, False
    return None, bool(holders)


def _read_live(cfg: WebappConfig) -> Tuple[List[Dict[str, Any]], Optional[str], Dict[str, Any]]:
    live, error = read_live_sessions(cfg.session_host_port)
    state = board.read_sessions_state(Path(cfg.sessions_state_file))
    return live, error, state["rows"]


async def live_session_on(
    cfg: WebappConfig, located: conversation_link.Located, conversation_id: str,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """``(session, busy)`` for ``conversation_id``, as :func:`_match_live`
    answers it.

    503 when the session-host's list can't be read: whether a session runs the
    conversation is then unknown, and a launch would risk a second one.
    """
    live, error, rows = await run_on(SESSION_FILES, _read_live, cfg)
    if error:
        raise HTTPException(
            status_code=503,
            detail="The session list can't be read right now, so it is unknown "
                   "whether that conversation is already open: try again in a moment",
        )
    dirs = [located.cwd, str(located.entry.project_dir) if located.entry else ""]
    return await run_on(SESSION_FILES, _match_live, conversation_id, located.folder, dirs, live, rows)


def _entries(cfg: WebappConfig) -> List[AppEntry]:
    return live_claude_code_entries(Path(cfg.projects_dir), list(cfg.projects_ignore))


def locate_or_raise(cfg: WebappConfig, conversation_id: str, hint: str = "") -> conversation_link.Located:
    """The conversation's folder and project; 404 when Copilot has no such
    conversation here, 503 when its session-state folder can't be read.
    Blocking file IO, so off the event loop."""
    try:
        located = conversation_link.locate(conversation_id, _entries(cfg), hint)
    except OSError as exc:
        logger.warning("⚠️ resolve-conversation %s: session-state folder unreadable: %s", conversation_id[:8], exc)
        raise HTTPException(status_code=503, detail="Copilot's session-state folder can't be read") from exc
    if located is None:
        raise HTTPException(status_code=404, detail=f"This PC has no conversation {conversation_id}")
    return located


async def refuse_unless_resumable_here(cfg: WebappConfig, entry: AppEntry, conversation_id: str) -> None:
    """The launch half's check, run under :func:`conversation_launch_lock`:
    409 unless ``conversation_id`` is a Copilot conversation of ``entry``'s
    folder that no live session or running Copilot process holds."""
    try:
        located = await run_on(SESSION_FILES, locate_or_raise, cfg, conversation_id, entry.id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        raise HTTPException(status_code=409, detail=str(exc.detail)) from exc
    if located.cwd and located.cwd != canonical_dir(entry.project_dir):
        raise HTTPException(
            status_code=409, detail=f"That conversation ran in another folder, not {entry.name}")
    session, busy = await live_session_on(cfg, located, conversation_id)
    if busy:
        logger.info("ℹ️ launch of conversation %s refused: held by an unnamed Copilot process", conversation_id[:8])
        raise HTTPException(
            status_code=409,
            detail="That conversation is already running in a Copilot process on this PC: "
                   "open it from the Code tab instead of starting a second one",
        )
    if session is not None:
        sid = str(session.get("session_id") or "")
        logger.info("ℹ️ launch of conversation %s refused: live in session %s", conversation_id[:8], sid[:8])
        raise HTTPException(
            status_code=409,
            detail=f"That conversation is already open in a live session ({sid[:8]}): "
                   "open that session instead of starting a second one",
        )
    if not await run_on(SESSION_FILES, conversation_link.resumable, located):
        raise HTTPException(status_code=409, detail="That conversation has no prompt yet, so there is nothing to resume")


@router.get("/api/claude-code/resolve-conversation/{conversation_id}")
async def resolve_conversation(
    conversation_id: str, request: Request, project: str = Query(default="")
) -> Dict[str, Any]:
    """Where a Copilot conversation is on this PC, for the ``#resume/<id>`` link.

    ``project`` is an optional Coding project id the linking app knows; the
    lookup needs none, so it only names the project of a conversation that
    records no folder. Answers ``{conversation_id, app_id, name, live_sid,
    session, busy, resumable, timing_ms}``: ``live_sid``/``session`` name the
    live session already on it (``None`` for none), ``busy`` says a running
    Copilot process holds it but no session could be named (never launch
    then), ``resumable`` that a launch can resume it, ``app_id`` the project a
    launch would use (``None`` when the folder it ran in is not a Coding
    project). 400 for a malformed id, 404 when Copilot has no such
    conversation here, 503 when its folder or the session list can't be read.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    started = time.perf_counter()
    cid = conversation_link.normalize_id(conversation_id)
    if cid is None:
        raise HTTPException(status_code=400, detail="Not a Copilot conversation id")
    try:
        located = await run_on(SESSION_FILES, locate_or_raise, cfg, cid, project)
    except HTTPException as exc:
        if exc.status_code == 404:
            logger.info("ℹ️ resolve-conversation %s: not on this PC (%d ms)", cid[:8], _ms(started))
        raise
    located_ms = _ms(started)
    entry = located.entry
    session, busy = await live_session_on(cfg, located, cid)
    can_resume = (
        session is None and not busy and entry is not None
        and await run_on(SESSION_FILES, conversation_link.resumable, located)
    )
    total_ms = _ms(started)
    logger.info(
        "ℹ️ resolve-conversation %s: project=%s live=%s busy=%s resumable=%s (located %d ms, total %d ms)",
        cid[:8], entry.id if entry else "-", str(session.get("session_id"))[:8] if session else "-",
        busy, can_resume, located_ms, total_ms,
    )
    return {
        "conversation_id": cid,
        "app_id": entry.id if entry else None,
        "name": entry.name if entry else None,
        "live_sid": str(session.get("session_id")) if session else None,
        "session": session,
        "busy": busy,
        "resumable": bool(can_resume),
        "timing_ms": {"located": located_ms, "total": total_ms},
    }
