"""Team Mirror: publish a project to its team repo as one snapshot commit.

``GET    /api/team-mirror``                     -> ``{identity, identity_error, default_leave_out, projects: [{project, link,
                                                 source, status}]}``
``GET    /api/team-mirror-status/{project}``    -> one linked project's status row (``?refresh=1``)
``PUT    /api/team-mirror/links/{project}``     -> save the link (``team_url``, ``branch``, ``leave_out``)
``DELETE /api/team-mirror/links/{project}``     -> remove it
``POST   /api/team-mirror/test-access``         -> ``{ok, error}`` from a read-only ``ls-remote``
``POST   /api/team-mirror/{project}/preview``   -> what a publish would do, nothing written
``GET    /api/team-mirror/{project}/preview-step`` -> ``{step}``: what the running preview is doing
``POST   /api/team-mirror/{project}/pull``      -> fast-forwards the app folder, or says why not
``POST   /api/team-mirror/{project}/publish``   -> ``{result, ...}`` (``mode``, ``confirm_team_changes``, ``pr_body``,
                                                 ``publish_anyway``)

The list's rows are the linked projects, then the rest, each by the forge of the
project's own ``origin`` (``source``: GitLab, GitHub, then ``other`` and
``unknown`` together) and then A to Z; every reader shows them in that order.

The list never fetches: it serves each linked project's last saved status, so
the card opens at once, and the page then asks for the rows that are due one by
one. A saved row is reused for 30 minutes unless ``?refresh=1``. Links are
saved to the machine-local webapp config, never to either repo. Everything but
the list and the row status is passkey-gated (``src/middleware/routes.py``): a
publish pushes with this computer's git sign-in.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.webapp.route_pools import MIRROR_CHECKS, OUTBOUND, run_on
from app.webapp.routers._helpers import maybe_json
from src.safe_files.safe_redact import redact
from src.scanner import origin_url, scan_project_dirs
from src.team_mirror import forge, links, publish, scan, snapshot
from src.webapp_config import WebappConfig, update_webapp_config

logger = logging.getLogger(__name__)
router = APIRouter()

# The list's order inside the linked and the unlinked rows; any other source comes last.
_SOURCE_ORDER = {forge.GITLAB: 0, forge.GITHUB: 1}


def _project_dirs(cfg: WebappConfig) -> Dict[str, Path]:
    projects = scan_project_dirs(Path(cfg.projects_dir), list(cfg.projects_ignore))
    return {p.name: p.project_dir for p in projects if (p.project_dir / ".git").exists()}


def _context(cfg: WebappConfig, project: str, project_dir: Path, link: links.MirrorLink) -> publish.Context:
    return publish.Context(project, project_dir, link, scan.clean_terms(cfg.mirror_scan_terms), cfg.llm_hub_url,
                           llm_model=cfg.llm_model, term_list=cfg.mirror_term_list_path)


async def _linked(request: Request, project: str) -> publish.Context:
    cfg: WebappConfig = request.app.state.webapp_config
    dirs = await run_on(OUTBOUND, _project_dirs, cfg)
    if project not in dirs:
        raise HTTPException(status_code=404, detail="no such app in the projects folder")
    link = links.parse_links(cfg.team_mirrors).get(project)
    if link is None:
        raise HTTPException(status_code=404, detail="this app has no team repo linked")
    return _context(cfg, project, dirs[project], link)


def _rows(cfg: WebappConfig, dirs: Dict[str, Path]) -> List[Dict[str, Any]]:
    """Every project's row from the saved links and statuses: no fetch, no network."""
    saved = links.parse_links(cfg.team_mirrors)
    rows: List[Dict[str, Any]] = []
    for name in dirs:
        link: Optional[links.MirrorLink] = saved.get(name)
        rows.append({
            "project": name,
            "link": link.as_row() if link else None,
            "host": forge.remote_of(link.team_url).kind if link else None,
            "source": forge.source_of(origin_url(dirs[name]), cfg.gitlab_host),
            "status": publish.last_row(_context(cfg, name, dirs[name], link)) if link
            else {"project": name, "state": "not_linked"},
        })
    # Linked first, then by source. The sort is stable, so each block keeps the scan's A to Z.
    return sorted(rows, key=lambda r: (r["link"] is None, _SOURCE_ORDER.get(r["source"], len(_SOURCE_ORDER))))


@router.get("/api/team-mirror")
async def list_mirrors(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    dirs = await run_on(OUTBOUND, _project_dirs, cfg)
    rows = await run_on(OUTBOUND, _rows, cfg, dirs)
    identity, identity_error = await run_on(OUTBOUND, links.work_identity, Path(cfg.projects_dir))
    return {
        "identity": identity.__dict__ if identity else None,
        "identity_error": identity_error,
        "refresh_minutes": publish.STATUS_TTL_SECONDS // 60,
        "default_leave_out": list(links.DEFAULT_LEAVE_OUT),
        "projects": rows,
    }


# Outside the passkey-gated /api/team-mirror/ prefix: it only reads, as the list does.
@router.get("/api/team-mirror-status/{project}")
async def row_status(project: str, request: Request, refresh: bool = False) -> Dict[str, Any]:
    ctx = await _linked(request, project)
    return await run_on(MIRROR_CHECKS, publish.cached_status, ctx, refresh=refresh)


@router.put("/api/team-mirror/links/{project}")
async def save_link(project: str, request: Request) -> Any:
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    dirs = await run_on(OUTBOUND, _project_dirs, cfg)
    if project not in dirs:
        raise HTTPException(status_code=404, detail="no such app in the projects folder")
    try:
        link = links.checked_link({**body, "project": project})
    except links.LinkError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc), "field": exc.field})
    request.app.state.webapp_config = update_webapp_config(team_mirrors=links.with_link(cfg.team_mirrors, link))
    publish.forget_status(project)
    logger.info("ℹ️ team mirror: saved the link for %s", project)
    return {"ok": True, "link": link.as_row()}


@router.delete("/api/team-mirror/links/{project}")
async def delete_link(project: str, request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    request.app.state.webapp_config = update_webapp_config(team_mirrors=links.without_link(cfg.team_mirrors, project))
    publish.forget_status(project)
    logger.info("ℹ️ team mirror: removed the link for %s", project)
    return {"ok": True}


@router.post("/api/team-mirror/test-access")
async def test_access(request: Request) -> Any:
    body = await maybe_json(request)
    try:
        link = links.checked_link({**body, "project": "access-probe"})
    except links.LinkError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc), "field": exc.field})

    def probe() -> Optional[str]:
        repo = snapshot.scratch_repo("access-probe")
        return snapshot.check_access(repo, link.team_url, link.branch)

    try:
        problem = await run_on(OUTBOUND, probe)
    except snapshot.SnapshotError as exc:
        problem = redact(exc)
    return {"ok": problem is None, "error": problem}


@router.post("/api/team-mirror/{project}/preview")
async def preview(project: str, request: Request) -> Dict[str, Any]:
    ctx = await _linked(request, project)
    try:
        return await run_on(OUTBOUND, publish.preview, ctx)
    except snapshot.SnapshotError as exc:
        raise HTTPException(status_code=502, detail=redact(exc)) from exc


@router.get("/api/team-mirror/{project}/preview-step")
async def preview_step(project: str) -> Dict[str, str]:
    return {"step": publish.preview_step(project)}


@router.post("/api/team-mirror/{project}/pull")
async def pull_project(project: str, request: Request) -> Dict[str, Any]:
    ctx = await _linked(request, project)
    try:
        return await run_on(OUTBOUND, publish.pull, ctx)
    except publish.PublishBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/team-mirror/{project}/publish")
async def publish_project(project: str, request: Request) -> Any:
    ctx = await _linked(request, project)
    body = await maybe_json(request)
    mode = str(body.get("mode") or publish.MODE_MERGE)
    if mode not in publish.MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of {', '.join(publish.MODES)}")
    pr_body = body.get("pr_body")
    anyway = body.get("publish_anyway")
    try:
        return await run_on(
            OUTBOUND, publish.publish, ctx, mode=mode,
            confirm_team_changes=body.get("confirm_team_changes") is True,
            pr_body=pr_body if isinstance(pr_body, str) else None,
            publish_anyway=anyway if isinstance(anyway, str) else "",
        )
    except publish.PublishBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (snapshot.SnapshotError, forge.ForgeError) as exc:
        logger.warning("⚠️ team mirror: publish of %s failed: %s", project, exc)
        # ``transport`` tells Publish all which failures to try once more. A forge
        # step is never one: a request it timed out on may exist already.
        return JSONResponse(status_code=502, content={
            "detail": redact(exc), "transport": getattr(exc, "transport", False)})
