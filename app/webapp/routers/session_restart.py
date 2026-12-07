"""Restart one live session: stop it, then resume the same conversation.

The session menu's Restart for any Coding-tab session. The chief keeps its own
Restart (``/api/board/chief/ensure``), which also picks a conversation when
none is live; here the conversation is always the one the session holds now.

The conversation is read *before* the stop, because an ended Copilot drops the
process locks and the hook row that name it. A session with no conversation
folder on disk is refused with its own reason and left running: restarting it
would lose its history instead of keeping it.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Set

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import (
    BOARD_FILES,
    OUTBOUND,
    SESSION_FILES,
    SESSION_HOST,
    run_on,
)
from app.webapp.routers._helpers import (
    audit_off_loop,
    audit_session_start_and_maybe_mirror,
    client_ip,
    maybe_json,
    safe_int,
    spawn_launcher_session,
)
from app.webapp.routers.board_spawn import (
    SESSION_HOST_UNREACHABLE,
    read_live_sessions,
    stop_session_and_wait,
)
from src import audit, board
from src.agents import agent_of, resume_command_for
from src.chief import identity as chief_identity
from src.chief.conversation import live_conversation
from src.clients import session as session_client
from src.launching import launcher
from src.launching.flags import build_flags_for_restart
from src.launching.launcher import open_local_terminal_window, spawn_claude_session
from src.session_view.transcript_locate import copilot_events_for_id
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

# How long the old process gets to quit on its own before it is killed.
RESTART_STOP_WAIT_S = 8.0
RESTART_STOP_POLL_S = 0.25

# Sessions being restarted now: a second tap or a stale page must not stop the
# new process the first one is about to start.
_restarting: Set[str] = set()


def _refusal(live: Dict[str, Any], conversation: str, chief_label: str) -> str:
    """Why this session cannot be restarted, ``""`` when it can."""
    agent = agent_of(live)
    if live.get("kind", "pty") != "pty":
        return "a detached session has no process here to restart"
    if live.get("alive") is False:
        return "the session has already ended"
    if live.get("label") == chief_label:
        return "the chief has its own Restart"
    if not resume_command_for(agent):
        return f"{agent} cannot resume a conversation"
    if not conversation:
        return "no conversation is recorded for this session yet, so there is nothing to resume"
    if copilot_events_for_id(conversation) is None:
        return f"Copilot has no conversation {conversation[:8]} on this PC"
    return ""


@router.post("/api/claude-code/sessions/{sid}/restart")
async def restart_claude_session(sid: str, request: Request) -> Dict[str, Any]:
    """Stop a PTY session and start the same agent on the same conversation.

    The new process keeps the old one's folder, name, label, launch flags and
    manual title, and gets a new session id, returned as ``session_id``.
    Refusals (a detached row, an agent with no resume path, a conversation
    that is not on disk) are 409s that leave the session running.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    if sid in _restarting:
        raise HTTPException(status_code=409, detail="this session is already restarting")
    _restarting.add(sid)
    try:
        return await _restart(cfg, request, body, sid)
    finally:
        _restarting.discard(sid)


async def _restart(cfg: WebappConfig, request: Request, body: Dict[str, Any], sid: str) -> Dict[str, Any]:
    live, host_error = await run_on(SESSION_HOST, read_live_sessions, cfg.session_host_port)
    if host_error:
        logger.warning("⚠️ session restart refused: %s: %s", SESSION_HOST_UNREACHABLE, host_error)
        raise HTTPException(status_code=503, detail="The session host is unreachable, so nothing was restarted")
    state = await run_on(BOARD_FILES, board.read_sessions_state, Path(cfg.sessions_state_file))
    live = chief_identity.reconcile_chief_labels(live, state["rows"], cfg.fleet_config_dir)
    session = next((s for s in live if str(s.get("session_id")) == sid), None)
    if session is None:
        raise HTTPException(status_code=404, detail="no such session")
    conversation = await run_on(SESSION_FILES, live_conversation, live, state["rows"], session)
    reason = _refusal(session, conversation, chief_identity.CHIEF_LABEL)
    if reason:
        logger.info("ℹ️ session restart refused for %s: %s", sid[:8], reason)
        raise HTTPException(status_code=409, detail=reason)

    agent = agent_of(session)
    flags = build_flags_for_restart(agent, str(session.get("flags") or ""), conversation)
    # The old window goes with the old process, as in a Stop.
    try:
        await run_on(OUTBOUND, launcher.close_mirror_window, sid)
    except Exception as exc:  # noqa: BLE001
        logger.warning("🛑 mirror window close raised for %s: %s", sid[:8], exc)
    await stop_session_and_wait(cfg.session_host_port, sid, RESTART_STOP_WAIT_S, RESTART_STOP_POLL_S)
    await audit_off_loop(
        audit.audit_event, "session_stop", session=sid, mode="restart", client=client_ip(request),
    )
    try:
        new, new_sid = await spawn_launcher_session(
            spawn_claude_session, cfg,
            project_dir=Path(str(session.get("project_dir") or "")), name=str(session.get("name") or ""),
            flags=flags, agent=agent,
            rows=safe_int(body, "rows", int(session.get("rows") or 40)),
            cols=safe_int(body, "cols", int(session.get("cols") or 120)),
            label=str(session.get("label") or ""),
        )
    except HTTPException as exc:
        # The old process is gone and its conversation is intact on disk: say
        # so, so the owner resumes it from the picker instead of retrying blind.
        logger.warning("⚠️ session restart: %s stopped but did not come back: %s", sid[:8], exc.detail)
        raise HTTPException(
            status_code=exc.status_code,
            detail=f"The session was stopped but did not restart ({exc.detail}); its conversation is saved",
        ) from exc
    manual = str(session.get("manual_title") or "")
    if manual:
        try:
            await run_on(SESSION_HOST, session_client.rename, cfg.session_host_port, new_sid, manual)
        except session_client.SessionHostError as exc:
            logger.warning("⚠️ session restart could not carry the title to %s: %s", new_sid[:8], exc)
    await audit_session_start_and_maybe_mirror(
        cfg, request, body,
        sid=new_sid, agent=agent, name=str(session.get("name") or ""),
        project=str(session.get("project_dir") or ""),
        resume=True, resume_sid=conversation,
        audit_mod=audit, mirror_fn=open_local_terminal_window,
    )
    logger.info("ℹ️ session restart: %s -> %s on conversation %s", sid[:8], new_sid[:8], conversation[:8])
    return {"session_id": new_sid, "session": new, "resumed": True, "conversation": conversation}
