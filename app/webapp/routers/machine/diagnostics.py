"""Settings > Diagnostics: save the last N minutes of every Lite log to one file.

``POST /api/diagnostics``          ``{minutes}`` -> ``{name, path, records, bytes}``
``GET  /api/request-stats``        in-flight peak, budget verdicts per class, git-status cache age
``GET  /api/performance/health``   CPU, free memory, in-flight, agent processes, lanes against the worker cap
``GET  /api/heal-incidents``       the last forced webapp restarts, one short reason each
``GET  /api/lane-wake-trail``      each chief lane's turn ends in the last ``minutes`` and whether they reached the chief
``GET  /api/diagnostics/{name}``   -> that saved file, as plain text

The file is written on this PC by :mod:`src.diagnostics_bundle`, redacted
before it is written, and never sent anywhere; the GET is what lets the phone
download it. Both are passkey-gated (``src/middleware/routes.py``): the file
holds session lifecycle and chief traffic, terminal-grade content.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.webapp import chief_doorbell
from app.webapp.route_pools import APP_PROBES, MISC_FILES, run_on
from src import diagnostics_bundle, request_timing
from src import performance_health as performance_health_module
from src.build_info import build_identity
from src.chief.lanes import wake_trail
from src.monitoring import heal_incidents
from src.safe_files.safe_redact import redact
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

#: The build this process loaded, named in the file beside the checkout's.
_SERVED_SHA = build_identity().get("git_sha", "unknown")


class SaveRequest(BaseModel):
    minutes: int = 60


def _require_window(minutes: int) -> None:
    if minutes not in diagnostics_bundle.WINDOW_CHOICES_MINUTES:
        raise HTTPException(
            status_code=400,
            detail=f"minutes must be one of {list(diagnostics_bundle.WINDOW_CHOICES_MINUTES)}",
        )


def _git_status_age_s(request: Request) -> Optional[float]:
    """Seconds since the last git-status scan began, or ``None`` when none has run.

    Reads the cache the git-status route keeps on ``app.state`` and never
    scans: asking must not start the work it reports on.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    cache = getattr(request.app.state, "git_status_cache", None) or {}
    cached = cache.get((str(cfg.projects_dir), tuple(cfg.projects_ignore)))
    return None if cached is None else round(time.monotonic() - cached[0], 1)


@router.get("/api/request-stats")
async def request_stats(
    request: Request, window_s: float = Query(default=300.0, gt=0, le=900)
) -> Dict[str, Any]:
    """Read-only request health: what the timing middleware has seen since boot.

    ``max_inflight`` is the highest in-flight count in the last ``window_s``
    seconds, the number a benchmark reports beside its latencies. ``budgets``
    is the table in force, defaults with the config's ``request_budgets``
    laid over them. ``pools`` gives each thread pool's limit and ceiling and
    the calls running on it and waiting for it now.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    budgets = request_timing.resolve_budgets(
        request_timing.scaled_overrides(cfg.request_budgets, cfg.request_budget_scale)
    )
    return {
        **request_timing.STATS.snapshot(window_s),
        "budgets": {
            name: {"soft_s": b.soft_s, "hard_s": b.hard_s} for name, b in budgets.items()
        },
        "git_status_age_s": _git_status_age_s(request),
        "pools": request_timing.pool_snapshot(),
    }


@router.get("/api/performance/health")
async def performance_health(request: Request) -> Dict[str, Any]:
    """The read-only health line under Settings > Performance.

    CPU, free memory, requests in flight, agent processes and the live lane
    count against the worker cap. Off the event loop: the agent count walks the
    process list. A figure that could not be read is ``null`` with its reason
    under ``unknown``, never zero.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(APP_PROBES, performance_health_module.read, cfg)


def _incidents() -> List[Dict[str, str]]:
    return [
        {key: diagnostics_bundle.redact(text) for key, text in heal_incidents.page_row(row).items()}
        for row in heal_incidents.read()
    ]


@router.get("/api/heal-incidents")
async def list_heal_incidents() -> Dict[str, Any]:
    """The incidents the tray ended with a forced restart, newest first.

    Token-gated like the health line, not passkey-gated: a time, a state and an
    error's own words, redacted, with no log text.
    """
    return {"incidents": await run_on(MISC_FILES, _incidents)}


@router.get("/api/lane-wake-trail")
async def lane_wake_trail(request: Request, minutes: int = 60) -> Dict[str, Any]:
    """Each chief-managed lane of the last ``minutes`` with why it last sat idle.

    ``doorbell`` is the chief doorbell's newest decision, ``None`` before its first one
    (``chief_ops.py doctor`` reads it). Token-gated like the incidents: lane names, times
    and verdicts, no log text.
    """
    _require_window(minutes)
    trail = await run_on(MISC_FILES, wake_trail.build_from_config, request.app.state.webapp_config, minutes)
    return {**trail, "doorbell": chief_doorbell.last_decision()}


@router.post("/api/diagnostics")
async def save_diagnostics(body: SaveRequest, request: Request) -> Dict[str, Any]:
    _require_window(body.minutes)
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        saved = await run_on(
            MISC_FILES,
            diagnostics_bundle.save_bundle,
            diagnostics_bundle.sources_from_config(cfg),
            body.minutes,
            literals=diagnostics_bundle.configured_secrets(cfg),
            served_sha=_SERVED_SHA,
        )
    except (OSError, ValueError) as exc:
        logger.warning(f"⚠️ diagnostics not saved: {exc}")
        raise HTTPException(status_code=500, detail=f"Diagnostics could not be saved: {redact(exc)}") from exc
    return {
        "name": saved.path.name,
        "path": str(saved.path),
        "records": saved.records,
        "bytes": saved.bytes,
    }


@router.get("/api/diagnostics/{name}")
async def download_diagnostics(name: str) -> FileResponse:
    path = diagnostics_bundle.bundle_path(name)
    if path is None:
        raise HTTPException(status_code=404, detail="No saved diagnostics file by that name")
    return FileResponse(path, media_type="text/plain; charset=utf-8", filename=name)
