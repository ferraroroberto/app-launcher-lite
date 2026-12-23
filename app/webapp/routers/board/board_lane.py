"""The Board drawer's structured steers: Pause, Continue and Restart.

Mounted under :mod:`app.webapp.routers.board.board`. Both routes are passkey-gated
(``middleware.routes._TERMINAL_GUARD_RULES``): each writes into a live
session, and only the owner's tap sends one.

* ``POST /api/board/sessions/{sid}/steer`` sends a fixed steer
  (:data:`src.board.cards.lane_steer.STEER_TEXT`) through the session-host's input
  path and answers with its verdict. A Pause is remembered with its delivery;
  a Continue clears it.
* ``POST /api/board/sessions/{sid}/restart`` quits a chief lane and resumes
  its own Copilot conversation in a fresh session in the same project folder
  (:func:`app.webapp.routers.sessions.session_restart.restart_session`), so the
  worktree, branch, uncommitted files and context all carry over.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import BOARD_FILES, OUTBOUND, SESSION_HOST, run_on
from app.webapp.routers._helpers import audit_off_loop, client_ip, maybe_json
from app.webapp.routers.board import board_chief
from app.webapp.routers.sessions.session_restart import restart_session
from src import audit
from src._fleet_contract import fleet_python
from src._json_io import read_json_or
from src.board.cards import lane_steer
from src.chief_session_end import read_registry
from src.clients import session as session_client
from src.subprocess_flags import NO_WINDOW
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/api/board/sessions/{sid}/steer")
async def steer_session(sid: str, request: Request) -> Dict[str, Any]:
    """Send one structured steer (Tailscale + passkey).

    Body: ``{"action": "pause"|"continue"}``; the text is the server's own.
    The answer carries the input route's verdict fields plus ``delivery``
    (``delivered``/``pending``/``unconfirmed``/``failed``). A refused send
    is still a 200 with ``delivery: "failed"`` and its ``reason``, so the
    card can show it; nothing here ever sends twice.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    action = str(body.get("action") or "").strip().lower()
    if action not in lane_steer.ACTIONS:
        raise HTTPException(status_code=400, detail=f"unknown steer: {action or '(none)'}")
    live, _state, host_error = await board_chief._live_sessions_with_chief_label(cfg)
    if host_error:
        raise HTTPException(status_code=503, detail="The session host is unreachable")
    sess = next((s for s in live if str(s.get("session_id")) == sid), None)
    if sess is None:
        raise HTTPException(status_code=404, detail="That session is not running")
    refusal = lane_steer.steer_refusal(sess)
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)
    text = lane_steer.STEER_TEXT[action]
    try:
        verdict = await run_on(SESSION_HOST,
            session_client.send_input, cfg.session_host_port, sid, text, True)
        verdict = verdict if isinstance(verdict, dict) else {}
        delivery = lane_steer.delivery_of(verdict)
        reason = "" if delivery == lane_steer.DELIVERED else str(verdict.get("reason") or "")
    except session_client.SessionHostError as exc:
        verdict, delivery, reason = {}, lane_steer.FAILED, str(exc)
    await run_on(BOARD_FILES, _remember, sid, action, delivery, reason)
    await audit_off_loop(
        audit.session_log, sid, "steer", action=action, delivery=delivery,
        reason=reason or None, client=client_ip(request),
    )
    return {
        "action": action,
        "delivery": delivery,
        "reason": reason,
        **{k: v for k, v in verdict.items() if k not in ("ok", "reason")},
    }


def _remember(sid: str, action: str, delivery: str, reason: str) -> None:
    """A Pause is recorded whatever its delivery; a Continue that left the
    session clears it, and one that failed leaves the Pause standing."""
    if action == lane_steer.PAUSE:
        lane_steer.record_pause(sid, delivery, reason)
    elif delivery != lane_steer.FAILED:
        lane_steer.clear_pause(sid)


def managed_lanes(path: Path) -> Optional[Set[str]]:
    """The chief's lane sids, ``None`` when the registry can't be read."""
    rows = read_registry(path)
    return None if rows is None else set(rows)


@router.post("/api/board/sessions/{sid}/restart")
async def restart_lane(sid: str, request: Request) -> Dict[str, Any]:
    """Quit a chief lane and resume its conversation in a new session (Tailscale + passkey).

    Body: ``{"rows": int, "cols": int}``. Every refusal (not a lane, no
    conversation on disk, a detached or ended session) is a 409 decided
    before anything is stopped, so it leaves the lane running. A lane that
    would not stop is a 502 and nothing is started; a failed start is a 502
    whose detail says the old session was stopped. The new session is told
    it was restarted (:data:`src.board.cards.lane_steer.RESTART_TEXT`), keeps the
    lane's title and takes over its chief registry row and active-issue marker.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    registry = Path(cfg.chief_managed_file)
    managed = await run_on(BOARD_FILES, managed_lanes, registry)
    mark = await run_on(BOARD_FILES, _managed_row, registry, sid)

    def lane_refusal(session: Dict[str, Any], conversation: str) -> str:
        return lane_steer.restart_refusal({**session, "state_sid": conversation}, managed) or ""

    result = await restart_session(
        cfg, request, body, sid, extra_refusal=lane_refusal, note=lane_steer.RESTART_TEXT)
    new_sid = str(result.get("session_id") or "")
    await run_on(BOARD_FILES, lane_steer.clear_pause, sid)
    project_dir = Path(str(result.get("project_dir") or ""))
    await _carry_lane_marks(cfg, sid, new_sid, mark, project_dir)
    await audit_off_loop(
        audit.audit_event, "lane_restart", session=sid, new_session=new_sid,
        conversation=result.get("conversation"), client=client_ip(request),
    )
    logger.info("✅ lane %s restarted as %s", sid[:8], new_sid[:8])
    return {**result, "restarted": True, "stopped": True, "old_session": sid}


def _managed_row(path: Path, sid: str) -> Optional[Dict[str, Any]]:
    """The chief's registry row for ``sid`` (``repo``, ``number``), ``None`` when absent."""
    rows = read_registry(path) or {}
    row = rows.get(sid)
    return row if isinstance(row, dict) else None


async def _carry_lane_marks(
    cfg: WebappConfig, old_sid: str, new_sid: str,
    mark: Optional[Dict[str, Any]], project_dir: Path,
) -> None:
    """Point the chief's lane registry and the issue's active marker at the new session.

    Best-effort, logged: the new session is already running, and a missed
    mark only costs the Board its lane chip until the lane writes its own.
    """
    repo = str((mark or {}).get("repo") or "")
    number = (mark or {}).get("number")
    if not repo or not isinstance(number, int) or isinstance(number, bool):
        logger.warning("⚠️ lane restart: no registry row for %s, so nothing re-marked", old_sid[:8])
        return
    chief_dir = Path(cfg.fleet_config_dir)
    lib = chief_dir / "skills" / "_lib"
    python = fleet_python(chief_dir)
    await _run_lib(python, [str(lib / "chief_managed.py"), "mark", new_sid, repo, str(number)])
    branch = await run_on(BOARD_FILES, _marker_branch, cfg, old_sid)
    if branch and project_dir.name:
        await _run_lib(
            python, [str(lib / "active_issue.py"), "add", str(project_dir), str(number), branch],
            owner=new_sid,
        )


def _marker_branch(cfg: WebappConfig, old_sid: str) -> str:
    """The branch of the active-issue marker ``old_sid`` owned, ``""`` when none."""
    path = Path(cfg.sessions_state_file).with_name("active-issues.json")
    rows = read_json_or(path, {}, "active issues", expect=dict)
    for row in (rows or {}).values():
        if isinstance(row, dict) and row.get("owner_session_id") == old_sid:
            return str(row.get("branch") or "")
    return ""


async def _run_lib(python: Path, args: List[str], *, owner: str = "") -> None:
    """Run one chief helper; ``owner`` becomes the row's owning session."""
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PID", "APP_LAUNCHER_SESSION_ID")}
    if owner:
        env["APP_LAUNCHER_SESSION_ID"] = owner
    try:
        done = await run_on(OUTBOUND,
            subprocess.run, [str(python), *args],
            capture_output=True, timeout=10, env=env, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("⚠️ lane restart: %s failed: %s", Path(args[0]).name, exc)
        return
    if done.returncode != 0:
        logger.warning("⚠️ lane restart: %s exited %s: %s", Path(args[0]).name,
                       done.returncode, (done.stderr or b"")[-300:])
