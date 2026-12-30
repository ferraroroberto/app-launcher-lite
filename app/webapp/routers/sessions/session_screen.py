"""Coding tab: a live session's terminal screen — read it, and type into it
(split out of ``session_transcript.py``).

Neither route reads the transcript. They read the PTY's current screen
(:mod:`src.session_view.screen.vt_screen`) and/or type keystrokes into the PTY, so
they share nothing with the transcript pager but the session lookup.
:mod:`app.webapp.routers.sessions.session_folder_trust` and
:mod:`app.webapp.routers.sessions.session_answer` type their answers through the same
writer.

``POST .../model`` switches a live session's model with Copilot's own
``/model`` command: it refuses what it can, accepts the switch as a
``model_switch`` job (:mod:`src.board.cards.answer_jobs`) and replies, and a
background task types it and settles the job. ``GET .../context`` reads the session's context-window
use off the same screen, which the overlay bar draws as a ring. Each route has
its own ``_TERMINAL_GUARD_RULES`` row.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, HTTPException, Request
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import InvalidHandshake, WebSocketException

from app.webapp.hot_poll import BuildSteps, session_poll
from app.webapp.route_pools import (
    BOARD_FILES,
    OUTBOUND,
    SESSION_FILES,
    SESSION_HOST,
    run_on,
)
from app.webapp.routers._helpers import audit_off_loop, maybe_json
from app.webapp.routers.board.board_spawn import (
    SESSION_HOST_UNREACHABLE,
    read_live_sessions,
)
from app.webapp.routers.sessions import session_load
from src import audit
from src.agents import agent_of
from src.board.cards import answer_jobs
from src.clients import session as session_client
from src.session_view.conversation import copilot_figures, copilot_session, model_switch
from src.session_view.screen.vt_screen import read_vt_screen
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()

# The gap between two keystrokes of one write. A TUI takes one key per input
# event, so each key is its own write; 0.35 s keeps two writes from landing in
# one read even on a loaded box.
_KEY_GAP_S = 0.35


def _refuse_if_host_unreachable(reason: Optional[str]) -> None:
    """503 for a POST whose session lookup could not reach the session-host
    — not the 409 "no longer running" a session that is gone gets,
    since this one may well be alive and the caller should retry."""
    if reason == SESSION_HOST_UNREACHABLE:
        raise HTTPException(
            status_code=503, detail="The session host is unreachable, so nothing was sent"
        )


class _PartialAnswer(Exception):
    """A write failed after ``sent`` of ``total`` had already gone in."""

    def __init__(self, sent: int, total: int, detail: str) -> None:
        super().__init__(detail)
        self.sent, self.total, self.detail = sent, total, detail


async def _type_into_pty(port: int, sid: str, keys: List[Tuple[str, bool]]) -> None:
    """Raw keystrokes over the session-host socket — the same ``input``
    frame the terminal's own key bar sends, so no bracketed-paste framing.
    ``role=pc`` so this short-lived connection never claims the PTY's size;
    whatever the host streams back is drained and dropped."""
    writes = [w for text, enter in keys for w in ([text, "\r"] if enter else [text])]
    sent = 0
    try:
        async with ws_connect(session_client.ws_url(port, sid, "pc"), max_size=None) as ws:
            async def drain() -> None:
                async for _ in ws:
                    pass

            drainer = asyncio.create_task(drain())
            try:
                for data in writes:
                    if sent:
                        await asyncio.sleep(_KEY_GAP_S)
                    await ws.send(json.dumps({"type": "input", "data": data}))
                    sent += 1
                # Let the last frame reach the host before the close does.
                await asyncio.sleep(_KEY_GAP_S)
            finally:
                drainer.cancel()
    except (OSError, InvalidHandshake, WebSocketException) as exc:
        raise _PartialAnswer(sent, len(writes), f"terminal socket failed: {exc}") from exc


# The last state logged per session, so a poll every few seconds leaves one
# line per change rather than one per tick.
_CONTEXT_SEEN: Dict[str, str] = {}


def _log_context(sid: str, state: str, detail: str = "") -> None:
    if _CONTEXT_SEEN.get(sid) == state:
        return
    _CONTEXT_SEEN[sid] = state
    logger.info("ℹ️ context %s: %s%s", sid[:8], state, f" ({detail})" if detail else "")


# --- Switching the session's model from the Chat view's model chip --------
#
# Copilot's own `/model` does the switch, for that session only
# (src.session_view.conversation.model_switch). It counts only once Copilot's event log,
# the source the chip already reads, reports the new model.

# How long a switch waits for Copilot to report the new model, and how often
# it looks.
_MODEL_CONFIRM_S = 10.0
_MODEL_POLL_S = 0.5

# What an untyped switch says (the 502 detail of _type_switch), which the
# worker tells apart from a partly typed one: nothing typed is a failure, some
# typed may have landed.
_SWITCH_NOT_SENT = "Switch not sent: nothing reached the terminal"
_SWITCH_PARTLY_SENT = "Switch only partly sent: check the terminal"


async def _live_session(cfg: WebappConfig, sid: str) -> Dict[str, Any]:
    """The session-host's row for ``sid``: 503 unreachable, 409 gone."""
    live, host_error = await run_on(SESSION_HOST, read_live_sessions, cfg.session_host_port)
    session = next((s for s in live if str(s.get("session_id")) == str(sid)), None)
    if session is None:
        _refuse_if_host_unreachable(SESSION_HOST_UNREACHABLE if host_error else None)
        raise HTTPException(status_code=409, detail="This session is no longer running")
    return session


async def _type_switch(cfg: WebappConfig, sid: str, keys: List[Tuple[str, bool]]) -> None:
    """Type the switch; a socket failure is a 502 saying how far it got."""
    try:
        await _type_into_pty(cfg.session_host_port, sid, keys)
    except _PartialAnswer as exc:
        await audit_off_loop(
            audit.session_log, sid, "model_switch", agent="copilot", reason="error",
            sent=exc.sent, detail=exc.detail[:200],
        )
        logger.info("⚠️ model switch %s failed after %d writes: %s", sid[:8], exc.sent, exc.detail[:200])
        raise HTTPException(
            status_code=502,
            detail=_SWITCH_NOT_SENT if exc.sent == 0 else _SWITCH_PARTLY_SENT,
        ) from exc


async def _copilot_screen(cfg: WebappConfig, session: Dict[str, Any]) -> Optional[List[str]]:
    """A Copilot session's current screen from the session-host's VT mirror:
    its PTY capture's tail is a run of partial repaints, not a screen."""
    return await read_vt_screen(
        cfg.session_host_port, str(session.get("session_id")),
        int(session.get("rows") or 40), int(session.get("cols") or 120),
    )


async def _copilot_switch_preflight(cfg: WebappConfig, session: Dict[str, Any], model: str) -> Path:
    """Refuse (409) what a switch can't start from, before anything is typed or
    stored; returns the event log the switch is confirmed against.

    Copilot never asks, and its event log records the model it moved to. It
    writes that log at the first prompt, so a session with none can't confirm
    a switch. A session already on ``model`` types nothing, so its screen
    can't refuse."""
    log = await run_on(SESSION_FILES, copilot_session.event_log, session, True)
    if log is None:
        raise HTTPException(
            status_code=409,
            detail="Copilot keeps no event log until its first prompt, so a switch couldn't be "
                   "confirmed: send a prompt first. Nothing was sent",
        )
    if await run_on(SESSION_FILES, copilot_session.current_model, log) == model:
        return log
    lines = await _copilot_screen(cfg, session)
    refusal = (copilot_session.switch_refusal(lines) if lines is not None
               else "Chat can't see the terminal's screen, so nothing was sent")
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)
    return log


async def _switch_copilot(
    cfg: WebappConfig, sid: str, keys: List[Tuple[str, bool]], model: str, log: Path
) -> Tuple[str, Optional[str]]:
    """``(outcome, detail)`` for an accepted switch: ``switched`` only once the
    event log reports ``model``, including when it already ran it and nothing
    was typed."""
    if await run_on(SESSION_FILES, copilot_session.current_model, log) == model:
        return "switched", None
    await _type_switch(cfg, sid, keys)
    loop = asyncio.get_running_loop()
    end = loop.time() + _MODEL_CONFIRM_S
    while loop.time() < end:
        if await run_on(SESSION_FILES, copilot_session.current_model, log) == model:
            return "switched", None
        await asyncio.sleep(_MODEL_POLL_S)
    return "unconfirmed", f"Copilot didn't report the switch to {model}: check the terminal"


# A switch's background task, held so it is not collected mid-run.
_SWITCH_TASKS: Set["asyncio.Task[None]"] = set()


@router.post("/api/claude-code/sessions/{sid}/model")
async def session_switch_model(sid: str, request: Request) -> Dict[str, Any]:
    """Switch a live session to another model (Tailscale + passkey).

    Body: ``{"model": str, "key": str}``: one of ``copilot_models`` and the
    page's own job key. Refused before anything is typed or stored: an agent
    with no in-session switch or a detached session (409), a model outside the
    list or a bad key (400), a session already switching (409), and a screen
    that can't be read or that waits on something else (409).

    Otherwise the switch is accepted at once as a ``model_switch`` job and
    ``{"ok": True, "job": {...}}`` comes back in the ``received`` state; the
    worker types the switch, and the job ends ``done`` only once Copilot's
    event log reports the new model, including when it already ran it and
    nothing was typed. Otherwise it ends ``unconfirmed`` with ``reason`` saying
    why, or ``failed`` when nothing reached the terminal. The session's row
    carries the job as ``model_switch`` while it is under way or unconfirmed.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    session = await _live_session(cfg, sid)
    agent = agent_of(session)
    value = body.get("model")
    try:
        key = answer_jobs.valid_key(body.get("key"))
        keys = model_switch.switch_keys(agent, value, cfg.copilot_models)
    except model_switch.SwitchRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if str(session.get("kind") or "pty") == "remote":
        raise HTTPException(
            status_code=409,
            detail="Chat can't switch a detached session's model: use /model in the PC console",
        )
    log = await _copilot_switch_preflight(cfg, session, value)
    job = await run_on(BOARD_FILES, answer_jobs.accept_switch, {
        "key": key, "label": value, "payload": {"sid": sid, "agent": agent, "model": value},
    })
    if job["key"] != key:
        raise HTTPException(status_code=409, detail=f"Already switching to {job['label']}: wait for it")
    if job["state"] == answer_jobs.RECEIVED:
        _start_model_switch(cfg, key, keys, log)
    logger.info("⌨️ model switch %s to %s: accepted", sid[:8], value)
    return {"ok": True, "job": answer_jobs.public(job)}


def _start_model_switch(cfg: WebappConfig, key: str, keys: List[Tuple[str, bool]], log: Path) -> None:
    """Run the accepted switch after the request has answered."""
    task = asyncio.get_running_loop().create_task(_run_model_switch(cfg, key, keys, log))
    _SWITCH_TASKS.add(task)
    task.add_done_callback(_SWITCH_TASKS.discard)


async def _run_model_switch(cfg: WebappConfig, key: str, keys: List[Tuple[str, bool]], log: Path) -> None:
    """Type the accepted switch and settle its job on what Copilot reported."""
    job = await run_on(BOARD_FILES, answer_jobs.claim, key, "switching")
    if job is None:
        return
    sid, model = job["payload"]["sid"], job["payload"]["model"]
    state, reason = answer_jobs.DONE, ""
    try:
        outcome, detail = await _switch_copilot(cfg, sid, keys, model, log)
        if outcome != "switched":
            state, reason = answer_jobs.UNCONFIRMED, detail or "Copilot did not report it"
    except HTTPException as exc:
        outcome = "failed" if exc.detail == _SWITCH_NOT_SENT else "unconfirmed"
        state = answer_jobs.FAILED if outcome == "failed" else answer_jobs.UNCONFIRMED
        reason = str(exc.detail)
    except Exception as exc:  # noqa: BLE001 — a crash must settle the job, not strand it running
        logger.exception("❌ model switch %s crashed", sid[:8])
        outcome, state, reason = "failed", answer_jobs.FAILED, f"unexpected error: {exc}"
    await run_on(BOARD_FILES, answer_jobs.update, key, state, reason=reason)
    await audit_off_loop(
        audit.session_log, sid, "model_switch", agent=job["payload"]["agent"], model=model, reason=outcome,
    )
    logger.info("⌨️ model switch %s to %s: %s", sid[:8], model, state)


@router.get("/api/claude-code/sessions/{sid}/context")
async def session_context(sid: str, request: Request) -> Dict[str, Any]:
    """How full the session's context window is, as its terminal's footer
    shows it now, or its event log where the footer is cut off (Tailscale +
    passkey).

    ``{"available", "percent", "percent_stale", "percent_estimated",
    "ai_credits", "reason"}``. ``ai_credits`` is the float the footer shows as
    ``Session: N AIC used`` (else the event log's total, the same figure),
    ``None`` once neither has shown one for
    :data:`~src.session_view.conversation.copilot_figures.KEEP_S`. ``percent`` is the int it
    shows as ``(NN%)``, else the log's estimate flagged ``percent_estimated``;
    the last one read is kept and flagged ``percent_stale`` while neither
    shows one; ``None`` when none was read since the session started or was
    last compacted.
    ``reason`` tells apart a session that is gone, an agent with no such
    figure, a detached one (no screen to read), a screen that can't be read
    (``no_screen``), and, with no percent to show, a footer that has shown no
    context figure yet (``not_showing``) or none since a compaction
    (``compacted``). The overlay bar polls it and draws an unknown value as
    "–", never as 0%.

    ``load`` is added when the session's CPU and memory could be read
    (:mod:`app.webapp.routers.sessions.session_load`); absent is unknown.

    Built through a per-session :class:`app.webapp.hot_poll.HotPoll`:
    past its deadline the answer is the last good one, with ``stale: true``
    and ``age_seconds``.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    poll = session_poll(request.app.state, "GET context", sid)
    answer = await poll.get(functools.partial(_build_context, cfg, sid))
    try:
        load = await run_on(OUTBOUND, session_load.reading_for, cfg, sid)
    except Exception as exc:
        logger.warning("⚠️ lane load unavailable: %s", exc.__class__.__name__)
        load = None
    return answer if load is None else {**answer, "load": load}


async def _context_screen(
    cfg: WebappConfig, sid: str, steps: BuildSteps
) -> Tuple[Optional[str], Optional[List[str]], Optional[Dict[str, Any]]]:
    """``(reason, lines, session)``: ``reason`` says why there is no screen to
    read (``session_not_found`` / ``session_host_unreachable`` /
    ``unsupported_agent`` / ``detached`` / ``no_screen``); otherwise ``lines``
    is the screen as the terminal shows it."""
    live, host_error = await steps.run("read_live_sessions", read_live_sessions, cfg.session_host_port)
    session = next((s for s in live if str(s.get("session_id")) == str(sid)), None)
    if session is None:
        return (SESSION_HOST_UNREACHABLE if host_error else "session_not_found"), None, None
    if agent_of(session) != "copilot":
        return "unsupported_agent", None, session
    if str(session.get("kind") or "pty") == "remote":
        return "detached", None, session
    lines = await _copilot_screen(cfg, session)
    return (None if lines is not None else "no_screen"), lines, session


async def _build_context(cfg: WebappConfig, sid: str, steps: BuildSteps) -> Dict[str, Any]:
    reason, lines, session = await _context_screen(cfg, sid, steps)
    if reason == "session_not_found":
        _CONTEXT_SEEN.pop(sid, None)
        copilot_figures.forget(sid)
        return {"available": False, "percent": None, "percent_stale": False,
                "ai_credits": None, "reason": reason}
    log = None if session is None else await run_on(SESSION_FILES, copilot_session.session_usage, session)
    figures = copilot_figures.observe(sid, lines, log)
    if reason is None and figures.percent is None:
        reason = "not_showing" if log is None or log.compacted_at is None else "compacted"
    state = reason or ("stale" if figures.percent_stale else "showing")
    detail = "" if figures.percent is None else f"{figures.percent}%"
    if figures.percent_estimated:
        detail += " estimated"
    if figures.ai_credits is not None:
        detail = f"{detail} {figures.ai_credits} AIC".strip()
    _log_context(sid, state, detail)
    return {"available": lines is not None, "percent": figures.percent,
            "percent_stale": figures.percent_stale, "percent_estimated": figures.percent_estimated,
            "ai_credits": figures.ai_credits,
            "reason": reason}
