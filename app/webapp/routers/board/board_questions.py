"""Remove question on the Board: drop one chief question with no chief turn, and its Undo.

    POST /api/board/questions/{id}/dismiss → remove it from the plan (Tailscale + passkey)
    POST /api/board/questions/{id}/restore → put it back (Tailscale + passkey)

Mounted under :mod:`app.webapp.routers.board.board`. The edit is the Copilot folder's own
plan writer, through :mod:`src.chief.planning.plan_dismiss`; nothing is typed into the
chief's terminal. Each reply carries the plan as ``GET /api/board/chief-plan``
reads it now, so the Board redraws without waiting for its poll.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import BOARD_FILES, run_on
from app.webapp.routers._helpers import maybe_json
from src.chief.planning import answers as chief_answers
from src.chief.planning import plan_dismiss
from src.safe_files.safe_redact import redact
from src.webapp_config import WebappConfig

router = APIRouter()


def _plan_now(cfg: WebappConfig) -> Dict[str, Any]:
    return chief_answers.read_plan_with_answers(Path(cfg.chief_plan_file), cfg.gitlab_group, cfg.gitlab_host)


# The plan writer's question id: a lowercase letter, then up to 31 letters, digits or hyphens.
_QUESTION_ID = re.compile(r"[a-z][a-z0-9-]{0,31}")


def _question_id(item_id: str) -> str:
    if not _QUESTION_ID.fullmatch(item_id):
        raise HTTPException(status_code=400, detail="not a question id")
    return item_id


@router.post("/api/board/questions/{item_id}/dismiss")
async def post_question_dismiss(item_id: str, request: Request) -> Dict[str, Any]:
    """Remove one chief question from the plan, typing nothing to the chief (Tailscale + passkey).

    Body: ``{"updated_at": <the plan version the Board showed>}``. 409 when the plan
    changed since (a re-asked question is never removed by a tap on its old copy),
    404 when nothing waits under the id, 503 when the Copilot folder cannot serve it.
    The reply carries the plan as ``GET /api/board/chief-plan`` reads it now.
    """
    item_id = _question_id(item_id)
    body = await maybe_json(request)
    updated_at = body.get("updated_at")
    if not isinstance(updated_at, str) or not updated_at:
        raise HTTPException(status_code=400, detail="updated_at must be the plan version")
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        await run_on(BOARD_FILES, plan_dismiss.dismiss,
                     cfg.fleet_config_dir, cfg.chief_plan_file, item_id, updated_at)
    except plan_dismiss.PlanDismissUnavailable as exc:
        raise HTTPException(status_code=503, detail=redact(exc))
    except plan_dismiss.PlanDismissStale:
        raise HTTPException(status_code=409, detail="The chief changed the plan; the question was not removed")
    except plan_dismiss.PlanDismissMissing:
        raise HTTPException(status_code=404, detail="That question is no longer waiting")
    except plan_dismiss.PlanDismissRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"removed": item_id, "plan": await run_on(BOARD_FILES, _plan_now, cfg)}


@router.post("/api/board/questions/{item_id}/restore")
async def post_question_restore(item_id: str, request: Request) -> Dict[str, Any]:
    """Undo a removal: the question returns to its place (Tailscale + passkey).

    404 when there is no removal to undo. The reply carries the plan now, and
    ``restored``, the question's id (a new one if the chief reused the old).
    """
    item_id = _question_id(item_id)
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        row = await run_on(BOARD_FILES, plan_dismiss.restore, cfg.fleet_config_dir, cfg.chief_plan_file, item_id)
    except plan_dismiss.PlanDismissUnavailable as exc:
        raise HTTPException(status_code=503, detail=redact(exc))
    except plan_dismiss.PlanDismissMissing:
        raise HTTPException(status_code=404, detail="Nothing to undo")
    except plan_dismiss.PlanDismissRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"restored": str(row.get("id") or item_id),
            "plan": await run_on(BOARD_FILES, _plan_now, cfg)}
