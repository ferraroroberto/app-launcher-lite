"""A live session's share of the machine, and the processes behind it.

``GET /api/claude-code/sessions/{sid}/load`` backs the sheet a Code row's CPU
percentage opens: the session's reading plus its processes (name, CPU share,
memory; no command line or path). Public, token-gated, like the list the
figure sits in.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Request

from app.webapp.route_pools import OUTBOUND, run_on
from src.clients import hub_endpoint
from src.monitoring import lane_load
from src.webapp_config import WebappConfig

router = APIRouter()


def reading_for(cfg: WebappConfig, sid: str) -> Optional[Dict[str, Any]]:
    """One session's reading, or ``None`` when unknown. Blocking."""
    base = hub_endpoint.resolve(str(cfg.llm_hub_url or "")).url
    return lane_load.readings(base, [sid]).get(sid)


def _details(cfg: WebappConfig, sid: str) -> Dict[str, Any]:
    return {"load": reading_for(cfg, sid), **lane_load.processes(sid)}


@router.get("/api/claude-code/sessions/{sid}/load")
async def session_load(sid: str, request: Request) -> Dict[str, Any]:
    """``{load, state, processes, total}``; ``state`` is ``unknown`` when the
    process list could not be read, never an empty ``ok`` list."""
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(OUTBOUND, _details, cfg, sid)
