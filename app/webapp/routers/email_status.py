"""Settings > Email: whether folder-explorer can serve the owner's email, read live.

``GET /api/email/status`` is what the Settings sheet shows and what the chief's
``email`` verbs read first. With the switch off it answers ``enabled: false`` without
probing anything; with it on it asks folder-explorer's status once, on a pool, so a
stopped folder-explorer costs this launcher nothing but that one bounded probe.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request

from app.webapp.route_pools import SERVICE_CALLS, run_on
from src.clients import folder_explorer
from src.webapp_config import WebappConfig

router = APIRouter()


@router.get("/api/email/status")
async def email_status(request: Request) -> Dict[str, Any]:
    """``{enabled, state, reason, base_url}``; ``state`` is off, available, not-answering or not-set-up."""
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(SERVICE_CALLS, folder_explorer.read_status, cfg.email_enabled)
