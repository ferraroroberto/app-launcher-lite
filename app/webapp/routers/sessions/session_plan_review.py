"""Board: approve or refine the plan a Copilot lane stopped on.

In plan mode Copilot ends with a "Plan Ready for Review" dialog and waits
(:mod:`src.session_view.screen.plan_review`). The Board card for such a lane offers
Approve and Refine, which answer that dialog for the owner.

``POST /api/claude-code/sessions/{sid}/plan-review`` re-checks at send time that
the call the card names is still the one waiting in the event log and that the
dialog is on the session's screen, finds the option by its text (the numbers
move with the model's recommendation), and types it. Raw keys, never ``/input``,
which frames text as a paste. Its own ``_TERMINAL_GUARD_RULES`` row makes it
passkey-gated like ``/input``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Set

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import SESSION_FILES, run_on
from app.webapp.routers._helpers import audit_off_loop, maybe_json
from app.webapp.routers.sessions.session_answer import _tail
from app.webapp.routers.sessions.session_screen import (
    _copilot_screen,
    _PartialAnswer,
    _refuse_if_host_unreachable,
    _type_into_pty,
)
from app.webapp.routers.sessions.session_transcript import resolve_source
from src import audit
from src.session_view.screen import plan_review
from src.transcript_flavors.ask_user_question import FREE_TEXT_MAX
from src.transcript_flavors.copilot_plan import PendingPlan, pending_plan
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()

ACTIONS = ("approve", "refine")

_NOT_WAITING = "This plan is no longer waiting for review, so nothing was sent"
_NOT_SHOWN = ("The terminal doesn't show the plan's options, so nothing was sent: "
              "open the session to answer it")
_BUSY = "This plan is already being answered"
_NOT_PRESSED = "The cursor never reached Suggest changes, so the note was not typed: open the session"
_PARTLY = "The plan answer was only partly sent: check the terminal"

# How long the log gets to show the call closed after Enter, and how long the cursor
# gets to land on "Suggest changes" after its digit; each is looked at this often.
_CONFIRM_S = 6.0
_CURSOR_S = 3.0
_POLL_S = 0.4

# Sessions with a plan answer being typed: two taps would answer one dialog twice.
_answering: Set[str] = set()


async def _pending(path: Any) -> Optional[PendingPlan]:
    """The plan the event log leaves waiting; ``None`` when none, or when the log can't be read."""
    try:
        return pending_plan(await run_on(SESSION_FILES, _tail, path))
    except OSError:
        return None


async def _wait_for(check: Callable[[], Awaitable[bool]], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    # request-budget-exempt: a one-shot wait inside an answer someone is sending, capped by `seconds`
    while True:
        if await check():
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(_POLL_S)


async def _dialog(cfg: WebappConfig, session: Dict[str, Any]) -> Optional[plan_review.PlanReview]:
    lines = await _copilot_screen(cfg, session)
    return None if lines is None else plan_review.parse_prompt(lines)


@router.post("/api/claude-code/sessions/{sid}/plan-review")
async def session_plan_review(sid: str, request: Request) -> Dict[str, Any]:
    """Approve the plan the lane waits on, or send it a note to revise it (Tailscale + passkey).

    Body: ``{"action": "approve"|"refine", "call_id": str, "note": str}``; ``note``
    is the refine's text. A 409 and nothing typed when the call is not the one
    waiting, the session is gone or detached, or the dialog is not on the screen.
    ``confirmed`` is whether the event log showed the call closed within a few
    seconds: ``false`` means the keys went in and nothing confirmed them.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    action = str(body.get("action") or "").strip().lower()
    if action not in ACTIONS:
        raise HTTPException(status_code=400, detail=f"unknown plan action: {action or '(none)'}")
    call_id = body.get("call_id")
    if not isinstance(call_id, str) or not call_id:
        raise HTTPException(status_code=400, detail="call_id must be a string")
    note = plan_review.clean_note(body.get("note")) if action == "refine" else ""
    if action == "refine" and not note:
        raise HTTPException(
            status_code=400,
            detail=f"A note of 1 to {FREE_TEXT_MAX} characters is needed to refine the plan")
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
    waiting = await _pending(path)
    if waiting is None or waiting.call_id != call_id:
        logger.info("ℹ️ plan review %s refused: plan ...%s is not the pending one", sid[:8], call_id[-8:])
        raise HTTPException(status_code=409, detail=_NOT_WAITING)
    if sid in _answering:
        raise HTTPException(status_code=409, detail=_BUSY)
    _answering.add(sid)
    try:
        confirmed = await _answer(cfg, session, sid, path, call_id, action, note)
    finally:
        _answering.discard(sid)
    await audit_off_loop(
        audit.session_log, sid, "plan_review", action=action, reason="confirmed" if confirmed else "unverified")
    logger.info("⌨️ plan review %s: %s (%s)", sid[:8], action, "closed" if confirmed else "still waiting")
    return {"ok": True, "action": action, "confirmed": confirmed}


async def _answer(
    cfg: WebappConfig, session: Dict[str, Any], sid: str, path: Any, call_id: str, action: str, note: str,
) -> bool:
    """Type the answer; ``True`` once the log shows the call closed. Raises an
    :class:`HTTPException` saying how far it got when it cannot."""
    prompt = await _dialog(cfg, session)
    key = (prompt.approve_key if action == "approve" else prompt.refine_key) if prompt else ""
    if prompt is None or not key:
        logger.info("ℹ️ plan review %s: no %s option on the screen", sid[:8], action)
        raise HTTPException(status_code=409, detail=_NOT_SHOWN)
    port = cfg.session_host_port
    try:
        if action == "approve":
            await _type_into_pty(port, sid, plan_review.approve_keys(prompt))
        else:
            await _type_into_pty(port, sid, plan_review.refine_cursor_keys(prompt))
            if not await _wait_for(lambda: _cursor_on(cfg, session, key), _CURSOR_S):
                logger.warning("⚠️ plan review %s: the cursor did not reach option %s", sid[:8], key)
                raise HTTPException(status_code=502, detail=_NOT_PRESSED)
            await _type_into_pty(port, sid, plan_review.note_keys(note))
    except _PartialAnswer as exc:
        logger.warning("⚠️ plan review %s not fully sent: %s", sid[:8], exc.detail[:200])
        raise HTTPException(
            status_code=502, detail=_PARTLY if exc.sent else "Nothing reached the terminal") from exc

    async def closed() -> bool:
        try:
            now = pending_plan(await run_on(SESSION_FILES, _tail, path))
        except OSError:
            return False  # an unreadable log confirms nothing
        return now is None or now.call_id != call_id

    return await _wait_for(closed, _CONFIRM_S)


async def _cursor_on(cfg: WebappConfig, session: Dict[str, Any], key: str) -> bool:
    prompt = await _dialog(cfg, session)
    return prompt is not None and prompt.selected == key
