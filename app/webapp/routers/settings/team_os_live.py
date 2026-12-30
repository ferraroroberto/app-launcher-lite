"""The sessions running in a Team OS folder, and the names given to them.

    GET /api/team-os/live → {"available": bool, "sessions": [...]}  (token)

The Live now group is read from the session host, so a session shows before its
conversation is captured. It returns what the sessions list already does (names,
no transcript content). ``available: false`` means the host could not be asked,
never "nothing runs".

Each row also carries ``pin``: the saved conversation the session is on now
(``{source, skill, file, pinned}``), ``null`` while no capture names it.
``pin_unknown`` says that could not be established.

A rename of one of these sessions is also its conversation's title
(:func:`title_from_session`). One renamed before its Copilot session id is known
waits, and :func:`tick_forever` settles it once the id is.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Request

from app.webapp.route_pools import MISC_FILES, SESSION_HOST, run_on
from src import board
from src.clients import session as session_client
from src.team_os import live_state, titles
from src.team_os.session_capture import saved_captures
from src.team_os.sources import resolve_sources, skill_key
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

TICK_SECONDS = 5.0
# A dead session whose conversation id was never seen: its name is dropped.
_UNSEEN_GRACE_SECONDS = 3600

# What a row needs to be named (team-os/live-now.js) and opened.
_ROW_KEYS = (
    "session_id", "kind", "agent", "label", "name", "model", "project_dir",
    "started_at", "manual_title", "live_title", "prompt_title",
)


def _folder(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def team_os_sessions(cfg: WebappConfig) -> Callable[[Dict[str, Any]], bool]:
    """A test for "started in one of the skill sources' working folders". File IO."""
    folders = {_folder(source.cwd) for source in resolve_sources(cfg) if source.cwd}

    def _is(session: Dict[str, Any]) -> bool:
        folder = str(session.get("project_dir") or "")
        return bool(folder) and _folder(folder) in folders

    return _is


def title_from_session(cfg: WebappConfig, sessions: List[Dict[str, Any]], session: Dict[str, Any]) -> None:
    """After a session rename: give the name to its conversation. Blocking file IO.

    A cleared name leaves a conversation's title alone and drops what waited.
    """
    session_id = str(session.get("session_id") or "")
    title = str(session.get("manual_title") or "")
    if not session_id or not title:
        titles.forget_waiting(session_id)
        return
    if not team_os_sessions(cfg)(session):
        return
    conversation = live_state.current_conversations(cfg, sessions).get(session_id)
    if conversation and titles.set_title(conversation, title):
        titles.forget_waiting(session_id)
    else:
        titles.wait(session_id, title)


def _pins(cfg: WebappConfig, sessions: List[Dict[str, Any]]) -> Optional[Dict[str, Dict[str, Any]]]:
    """Each session's saved conversation by launcher session id, or ``None``: not known."""
    try:
        on_now = live_state.current_conversations(cfg, sessions)
        saved = saved_captures(cfg, set(on_now.values()))
    except (OSError, ValueError) as exc:
        logger.warning("⚠️ team os live list: saved conversations not known (%s)", exc.__class__.__name__)
        return None
    first = resolve_sources(cfg)[0]
    pins: Dict[str, Dict[str, Any]] = {}
    for session_id, sid in on_now.items():
        if sid not in saved:
            continue
        source, skill_id, path = saved[sid]
        # The entry the pin endpoint writes and the history list reads.
        entry = f"{skill_key(source, first, skill_id)}/{path.name}"
        pins[session_id] = {"source": source.id, "skill": skill_id, "file": path.name,
                            "pinned": entry in cfg.team_os_conversation_pins}
    return pins


def _live_rows(cfg: WebappConfig, sessions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per Team OS session, newest first, with its Board card's status."""
    mine = [s for s in sessions if s.get("alive", True)]
    mine = [s for s in mine if team_os_sessions(cfg)(s)]
    if not mine:
        return []
    cards: Dict[str, Dict[str, Any]] = {}
    complete = False
    try:
        state = board.read_sessions_state(Path(cfg.sessions_state_file))
        # Merged over every session: the claim walk needs the whole set.
        cards = {str(c.get("session_id")): c for c in board.merge_sessions(sessions, state["rows"])}
        complete = bool(state["available"])
    except (OSError, ValueError) as exc:
        logger.warning("⚠️ team os live list: session status not readable (%s)", exc.__class__.__name__)
    pins = _pins(cfg, sessions)
    rows = []
    for sess in mine:
        session_id = str(sess.get("session_id"))
        card = cards.get(session_id) or {}
        pin = (pins or {}).get(session_id)
        rows.append({
            **{key: sess.get(key) for key in _ROW_KEYS},
            "state": live_state.state_of([card.get("status")]).value,
            "age_seconds": card.get("age_seconds"),
            "pin": pin,
            # Without the hook state a session may be on a conversation its flags don't name.
            "pin_unknown": pin is None and (pins is None or not complete),
        })
    rows.sort(key=lambda r: str(r.get("started_at") or ""), reverse=True)
    return rows


@router.get("/api/team-os/live")
async def live_now(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        sessions = await run_on(SESSION_HOST, session_client.list_sessions, cfg.session_host_port)
    except session_client.SessionHostError as exc:
        logger.info("ℹ️ team os live list: session host unavailable (%s)", exc.__class__.__name__)
        return {"available": False, "sessions": []}
    return {"available": True, "sessions": await run_on(MISC_FILES, _live_rows, cfg, sessions)}


async def settle_waiting_names(cfg: WebappConfig) -> None:
    """One pass over the waiting names; an unreadable host drops nothing."""
    waiting = await run_on(MISC_FILES, titles.waiting_names)
    if not waiting:
        return
    try:
        sessions = await run_on(SESSION_HOST, session_client.list_sessions, cfg.session_host_port)
    except session_client.SessionHostError as exc:
        logger.debug("team os waiting names: live sessions not read (%s)", exc)
        return
    current = await run_on(MISC_FILES, live_state.current_conversations, cfg, sessions)
    alive = {str(s.get("session_id")) for s in sessions if s.get("alive", True)}
    for session_id, entry in waiting.items():
        if session_id in current:
            await run_on(MISC_FILES, titles.settle, session_id, current[session_id])
            logger.info("ℹ️ team os conversation titled from a name given before its id was known")
        elif session_id not in alive and time.time() - float(entry.get("at") or 0) > _UNSEEN_GRACE_SECONDS:
            await run_on(MISC_FILES, titles.forget_waiting, session_id)
            logger.info("ℹ️ team os waiting name dropped: its conversation was never seen")


async def tick_forever(app: Any) -> None:
    """The canonical loop: with nothing waiting a beat costs one file read."""
    while True:
        try:
            cfg = getattr(app.state, "webapp_config", None)
            if cfg is not None:
                await settle_waiting_names(cfg)
        except Exception:  # noqa: BLE001 — one bad beat must not end the timer
            logger.exception("❌ team os waiting-name beat failed")
        await asyncio.sleep(TICK_SECONDS)
