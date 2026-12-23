"""Board: allow or deny the tool call a Copilot lane stopped on.

When a tool call needs approval Copilot paints a permission dialog and waits
(:mod:`src.session_view.screen.permission_prompt`). The Board card for such a lane
offers Allow and Deny, which answer that dialog for the owner.

``POST /api/claude-code/sessions/{sid}/permission`` re-checks at send time that
the request the card names is still the only one waiting in the event log and
that the dialog for it is on the session's screen, finds the option by its text
(the numbers move), and types it. Raw keys, never ``/input``, which frames text
as a paste. Its own ``_TERMINAL_GUARD_RULES`` row makes it passkey-gated like
``/input``. Only a plain Yes or a plain No is ever typed.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Set

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import SESSION_FILES, run_on
from app.webapp.routers._helpers import audit_off_loop, maybe_json
from app.webapp.routers.sessions.session_answer import _tail
from app.webapp.routers.sessions.session_plan_review import _wait_for
from app.webapp.routers.sessions.session_screen import (
    _copilot_screen,
    _PartialAnswer,
    _refuse_if_host_unreachable,
    _type_into_pty,
)
from app.webapp.routers.sessions.session_transcript import resolve_source
from src import audit
from src.session_view.screen import permission_prompt
from src.transcript_flavors.copilot_permission import (
    PendingPermission,
    open_permissions,
    pending_permission,
)
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()

ACTIONS = ("allow", "deny")

_NOT_WAITING = "This request is no longer waiting for an answer, so nothing was sent"
_NOT_SHOWN = ("The terminal doesn't show this request's options, so nothing was sent: "
              "open the session to answer it")
_BUSY = "This request is already being answered"
_NOT_PRESSED = "The cursor never reached No, so Enter was not sent: open the session"
_PARTLY = "The answer was only partly sent: check the terminal"

# How long the log gets to show the request closed, and how long the cursor gets to
# land on "No, and tell Copilot ..." after its digit; each is looked at this often.
_CONFIRM_S = 6.0
_CURSOR_S = 3.0

# Sessions with an answer being typed: two taps would answer one dialog twice.
_answering: Set[str] = set()


async def _open(path: Any) -> Optional[PendingPermission]:
    """The one request the event log leaves waiting; ``None`` when none, several, or the log can't be read."""
    try:
        return pending_permission(await run_on(SESSION_FILES, _tail, path))
    except OSError:
        return None


async def _dialog(cfg: WebappConfig, session: Dict[str, Any]) -> Optional[permission_prompt.PermissionPrompt]:
    lines = await _copilot_screen(cfg, session)
    return None if lines is None else permission_prompt.parse_prompt(lines)


@router.post("/api/claude-code/sessions/{sid}/permission")
async def session_permission(sid: str, request: Request) -> Dict[str, Any]:
    """Allow the waiting tool call once, or deny it (Tailscale + passkey).

    Body: ``{"action": "allow"|"deny", "request_id": str}``. A 409 and nothing
    typed when the request is not the one waiting, the session is gone or
    detached, or its dialog is not on the screen. ``confirmed`` is whether the
    event log showed the request closed within a few seconds: ``false`` means
    the keys went in and nothing confirmed them.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    action = str(body.get("action") or "").strip().lower()
    if action not in ACTIONS:
        raise HTTPException(status_code=400, detail=f"unknown permission action: {action or '(none)'}")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        raise HTTPException(status_code=400, detail="request_id must be a string")
    reason, _flavor, path, _agent, _why, session = await resolve_source(sid, cfg)
    _refuse_if_host_unreachable(reason)
    if reason == "session_not_found":
        raise HTTPException(status_code=409, detail="This session is no longer running")
    if path is None or session is None:
        raise HTTPException(status_code=409, detail=_NOT_WAITING)
    if str(session.get("kind") or "pty") != "pty":
        raise HTTPException(
            status_code=409,
            detail="A detached session's screen can't be read, so nothing was sent: answer it in the PC console")
    waiting = await _open(path)
    if waiting is None or waiting.request_id != request_id:
        logger.info("ℹ️ permission %s refused: request ...%s is not the one waiting", sid[:8], request_id[-8:])
        raise HTTPException(status_code=409, detail=_NOT_WAITING)
    if sid in _answering:
        raise HTTPException(status_code=409, detail=_BUSY)
    _answering.add(sid)
    try:
        confirmed = await _answer(cfg, session, sid, path, waiting, action)
    finally:
        _answering.discard(sid)
    await audit_off_loop(
        audit.session_log, sid, "permission_answer", action=action, reason="confirmed" if confirmed else "unverified")
    logger.info("⌨️ permission %s: %s (%s)", sid[:8], action, "closed" if confirmed else "still waiting")
    return {"ok": True, "action": action, "confirmed": confirmed}


async def _answer(
    cfg: WebappConfig, session: Dict[str, Any], sid: str, path: Any, waiting: PendingPermission, action: str,
) -> bool:
    """Type the answer; ``True`` once the log shows the request closed. Raises an
    :class:`HTTPException` saying how far it got when it cannot."""
    prompt = await _dialog(cfg, session)
    key = (prompt.allow_key if action == "allow" else prompt.deny_key) if prompt else ""
    if prompt is None or not key or not permission_prompt.shows(prompt, waiting.intention):
        logger.info("ℹ️ permission %s: no %s option for this request on the screen", sid[:8], action)
        raise HTTPException(status_code=409, detail=_NOT_SHOWN)
    port = cfg.session_host_port
    try:
        if action == "allow":
            await _type_into_pty(port, sid, permission_prompt.allow_keys(prompt))
        else:
            await _type_into_pty(port, sid, permission_prompt.deny_cursor_keys(prompt))
            if not await _wait_for(lambda: _cursor_on(cfg, session, key), _CURSOR_S):
                logger.warning("⚠️ permission %s: the cursor did not reach option %s", sid[:8], key)
                raise HTTPException(status_code=502, detail=_NOT_PRESSED)
            await _type_into_pty(port, sid, permission_prompt.deny_submit_keys())
    except _PartialAnswer as exc:
        logger.warning("⚠️ permission %s not fully sent: %s", sid[:8], exc.detail[:200])
        raise HTTPException(
            status_code=502, detail=_PARTLY if exc.sent else "Nothing reached the terminal") from exc

    async def closed() -> bool:
        try:
            now = open_permissions(await run_on(SESSION_FILES, _tail, path))
        except OSError:
            return False  # an unreadable log confirms nothing
        return all(item.request_id != waiting.request_id for item in now)

    return await _wait_for(closed, _CONFIRM_S)


async def _cursor_on(cfg: WebappConfig, session: Dict[str, Any], key: str) -> bool:
    prompt = await _dialog(cfg, session)
    return prompt is not None and prompt.selected == key
