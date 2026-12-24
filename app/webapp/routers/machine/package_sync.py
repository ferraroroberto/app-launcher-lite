"""Package sync: move every repo that pins a versioned fleet package to a new version.

``GET  /api/package-sync``                 -> ``{packages: [{name, latest, error}], repos: [{id, name, package,
                                              pinned, latest, auto_merge, settings_error, revert_to}], run}``
                                              (``?refresh=1`` reads the package sources again)
``GET  /api/package-sync-progress``        -> the running (or last) run: ``done`` of ``total``, ``current``, ``results``
``POST /api/package-sync/run``             -> starts a run over every listed repo (or ``ids``) to the latest release;
                                              ``merge_all: true`` (Update all) merges every passing move,
                                              majors included
``POST /api/package-sync/revert/{id}``     -> starts a run moving one repo back to the version it was moved from
                                              (``?package=``)
``POST /api/package-sync/restart/{id}``    -> installs requirements, then runs that repo's ``tray.bat --restart``,
                                              for a result of the last run that offered it (``?package=``)
``POST /api/package-sync/fix/{id}``        -> files the fix for a failed result of the last run as an issue on
                                              that repo's GitLab project (or finds the open one for the same
                                              bump) and tells the chief (``?package=``);
                                              ``{repo, number, url, existed, chief}``

A run goes on on its own thread and survives a closed sheet; the GET above counts it. One run
at a time: a second start while one runs answers 409. The list and the progress are
token-gated; starting a run, restarting an app and filing a fix are passkey-gated (``src/middleware/routes.py``),
because a run commits, installs, runs each repo's gate and pushes with this computer's git sign-in.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import OUTBOUND, PACKAGE_SYNC, run_on
from app.webapp.routers._helpers import maybe_json
from src.build_info import repo_root
from src.chief.events import fix_filed
from src.clients import gitlab
from src.clients import session as session_client
from src.package_sync import failure, journal
from src.package_sync.move import Context
from src.package_sync.pins import Package, SourceError, released_versions
from src.package_sync.repos import PinnedRepo, find, pinned_repos
from src.package_sync.restart import RestartError, restart
from src.package_sync.run import Item, run_all
from src.package_sync.turns import with_turn_status
from src.progress.run_tracker import RUNNING, RunProgress, idle_run
from src.scanner import origin_url, scan_project_dirs
from src.team_mirror import forge
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

#: How long a source's release list is reused by the list; ``?refresh=1`` reads it again.
VERSIONS_TTL_S = 10 * 60

_RUN = RunProgress()
# The run in flight, held so it is not collected while its thread works.
_FLIGHT: Set["Future[Any]"] = set()
# Repo ids with a restart in flight, so a second tap does not stack a second one.
_RESTARTING: Set[str] = set()
# (repo id, package) with a filing in flight, so two taps cannot file two issues.
_FILING: Set[Tuple[str, str]] = set()
_versions_cache: Dict[Tuple[str, str], Tuple[float, List[str], str]] = {}


def _rows(cfg: WebappConfig) -> List[PinnedRepo]:
    projects = scan_project_dirs(Path(cfg.projects_dir), list(cfg.projects_ignore))
    return pinned_repos([p for p in projects if (p.project_dir / ".git").exists()])


def _versions(package: Package, source: str, cwd: Path, refresh: bool) -> Tuple[List[str], str]:
    """A source's releases and the error that kept it from answering, reused for :data:`VERSIONS_TTL_S`."""
    key = (package.name, source)
    hit = _versions_cache.get(key)
    if hit and not refresh and time.monotonic() - hit[0] < VERSIONS_TTL_S:
        return hit[1], hit[2]
    try:
        found, error = released_versions(package, source, cwd), ""
    except SourceError as exc:
        found, error = [], str(exc)
    _versions_cache[key] = (time.monotonic(), found, error)
    return found, error


def _listing(cfg: WebappConfig, refresh: bool) -> Dict[str, Any]:
    rows = _rows(cfg)
    cwd = Path(cfg.projects_dir)
    entries = journal.read()
    packages: Dict[str, Dict[str, Any]] = {}
    repos = []
    for row in rows:
        found, error = _versions(row.package, row.source, cwd, refresh)
        latest = found[-1] if found else None
        if row.package.name not in packages or (row.source == row.package.source):
            packages[row.package.name] = {"name": row.package.name, "latest": latest, "error": error or None}
        repos.append({**row.to_dict(), "latest": latest, "source_error": error or None,
                      "revert_to": journal.revert_target(entries, row.id, row.package.name, row.pinned)})
    return {"packages": list(packages.values()), "repos": repos}


def _sessions(cfg: WebappConfig) -> Optional[List[Dict[str, Any]]]:
    try:
        live = session_client.list_sessions(cfg.session_host_port)
        return with_turn_status(live, Path(cfg.sessions_state_file))
    except Exception as exc:  # noqa: BLE001 -- an unlisted roster skips the repo, it never passes it
        logger.warning("⚠️ package sync: the live sessions could not be listed (%s)", exc)
        return None


def _snapshot() -> Dict[str, Any]:
    return _RUN.snapshot() or idle_run()


def _start(cfg: WebappConfig, items: List[Item], merge_all: bool = False) -> Dict[str, Any]:
    """Begin a run over ``items`` on its own thread; 409 while one runs.

    The check and the begin run with no await between them, so two taps cannot both start one.
    The run is handed to its pool here, not from a task, so it starts whatever the event loop does next.
    """
    if _snapshot()["state"] == RUNNING:
        raise HTTPException(status_code=409, detail="a package sync is already running")
    _RUN.begin(len(items))
    ctx = Context(sessions=lambda: _sessions(cfg), gitlab_host=cfg.gitlab_host, run=_snapshot()["run"],
                  own_root=repo_root(), gitlab_group=cfg.gitlab_group, merge_all=merge_all)
    names = ", ".join(sorted({row.name for row, _ in items}))
    logger.info("ℹ️ package sync: run %s%s started over %d repos (%s)", ctx.run,
                " (update all)" if merge_all else "", len(items), names)

    def _done(future: "Future[Any]") -> None:
        _FLIGHT.discard(future)
        _versions_cache.clear()
        if future.exception() is not None:  # run_all already ended the progress with the error
            logger.error("❌ package sync: run %s stopped (%s)", ctx.run, future.exception())

    future = PACKAGE_SYNC.submit(run_all, items, ctx, _RUN, Path(cfg.projects_dir))
    _FLIGHT.add(future)
    future.add_done_callback(_done)
    return _snapshot()


@router.get("/api/package-sync")
async def package_sync_list(request: Request, refresh: bool = False) -> Dict[str, Any]:
    """Every repo that pins a package, with its pin, the latest release and whether it merges itself."""
    cfg: WebappConfig = request.app.state.webapp_config
    listing = await run_on(OUTBOUND, _listing, cfg, refresh)
    return {**listing, "run": _snapshot()}


@router.get("/api/package-sync-progress")
async def package_sync_progress() -> Dict[str, Any]:
    """How far the running (or last) run is."""
    return _snapshot()


@router.post("/api/package-sync/run")
async def package_sync_run(request: Request) -> Dict[str, Any]:
    """Move every listed repo (or the ``ids`` sent) to its package's latest release, one at a time."""
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    ids = body.get("ids") if isinstance(body, dict) else None
    rows = await run_on(OUTBOUND, _rows, cfg)
    if isinstance(ids, list):
        wanted = {str(i) for i in ids}
        rows = [r for r in rows if r.id in wanted]
    if not rows:
        raise HTTPException(status_code=400, detail="no repo pins a package")
    return _start(cfg, [(row, None) for row in rows],
                  merge_all=isinstance(body, dict) and body.get("merge_all") is True)


@router.post("/api/package-sync/revert/{project_id}")
async def package_sync_revert(project_id: str, request: Request, package: str = "") -> Dict[str, Any]:
    """Move one repo back to the version its last merged move came from, through the same steps."""
    cfg: WebappConfig = request.app.state.webapp_config
    row = find(await run_on(OUTBOUND, _rows, cfg), project_id, package or None)
    if row is None:
        raise HTTPException(status_code=404, detail="that repo pins no package")
    entries = await run_on(OUTBOUND, journal.read)
    target = journal.revert_target(entries, row.id, row.package.name, row.pinned)
    if not target:
        raise HTTPException(status_code=409, detail=f"no merged move to {row.pinned} is on record for {row.name}")
    return _start(cfg, [(row, target)])


@router.post("/api/package-sync/restart/{project_id}")
async def package_sync_restart(project_id: str, request: Request, package: str = "") -> Dict[str, Any]:
    """Restart one app the last run left on the old version, through its own ``tray.bat``."""
    cfg: WebappConfig = request.app.state.webapp_config
    run = _snapshot()
    if run["state"] == RUNNING:
        raise HTTPException(status_code=409, detail="a package sync is running")
    offered = next((r for r in run["results"] if r.get("id") == project_id and r.get("package") == package
                    and r.get("restart") == "tray"), None)
    if offered is None:
        raise HTTPException(status_code=404, detail="the last run offers no restart for that repo")
    row = find(await run_on(OUTBOUND, _rows, cfg), project_id, package)
    if row is None:
        raise HTTPException(status_code=404, detail="that repo pins no package")
    if project_id in _RESTARTING:
        raise HTTPException(status_code=409, detail=f"{row.name} is already restarting")
    _RESTARTING.add(project_id)
    try:
        await run_on(PACKAGE_SYNC, restart, row, str(offered["to"]), Context(sessions=lambda: []))
    except RestartError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    finally:
        _RESTARTING.discard(project_id)
    return {"restarted": project_id}


def _gitlab_project(cfg: WebappConfig, row: PinnedRepo) -> Optional[Tuple[str, str]]:
    """``(namespace, project)`` of the repo's origin under the configured GitLab group; None when it is not there."""
    origin, group = origin_url(row.path), cfg.gitlab_group.strip("/")
    if not origin or not group or forge.source_of(origin, cfg.gitlab_host) != forge.GITLAB:
        return None
    path = forge.remote_of(origin).path
    if not path.lower().startswith(group.lower() + "/"):
        return None
    namespace, _, project = path.rpartition("/")
    return namespace, project


def _file_fix(cfg: WebappConfig, namespace: str, repo: str, result: Dict[str, Any]) -> Dict[str, Any]:
    title = failure.fix_title(result)
    url = gitlab.open_issue_titled(namespace, repo, title, cfg.gitlab_host)
    existed = url is not None
    if url is None:
        url = gitlab.create_issue(namespace, repo, title, result["fix_prompt"], cfg.gitlab_host, ("bug",))
    number = gitlab.issue_number_from_url(url)
    # The chief's plan holds one row per issue, so telling it again about an open one is safe.
    chief = fix_filed.FAILED if number is None else fix_filed.publish_fix_filed(
        Path(cfg.chief_inbox_dir), repo, number, url, title, {"repo": None, "issue": None, "pr": None},
        excerpt=f"Filed from a failed package sync gate: {title}",
    )
    logger.info("ℹ️ package sync: fix for %s %s at %s (chief %s)", repo,
                "already filed" if existed else "filed", url, chief)
    return {"repo": repo, "number": number, "url": url, "existed": existed, "chief": chief}


@router.post("/api/package-sync/fix/{project_id}")
async def package_sync_fix(project_id: str, request: Request, package: str = "") -> Dict[str, Any]:
    """File one failed repo's fix prompt as an issue and hand it to the chief."""
    cfg: WebappConfig = request.app.state.webapp_config
    result = next((r for r in _snapshot()["results"] if r.get("id") == project_id and r.get("package") == package
                   and r.get("fix_prompt")), None)
    if result is None:
        raise HTTPException(status_code=404, detail="the last run has no failed move for that repo")
    key = (project_id, package)
    if key in _FILING:
        raise HTTPException(status_code=409, detail=f"{result['name']} is already being filed")
    _FILING.add(key)
    try:
        row = find(await run_on(OUTBOUND, _rows, cfg), project_id, package)
        project = await run_on(OUTBOUND, _gitlab_project, cfg, row) if row is not None else None
        if project is None:
            raise HTTPException(status_code=409, detail=(
                f"{result['name']} has no origin in the GitLab group Settings names, so no issue can be filed; "
                "copy the fix prompt instead"))
        return await run_on(OUTBOUND, _file_fix, cfg, *project, result)
    except gitlab.GlabError as exc:
        logger.warning("⚠️ package sync: the fix for %s was not filed (%s)", result["name"], exc)
        raise HTTPException(status_code=502, detail=f"glab could not file the issue: {exc}")
    finally:
        _FILING.discard(key)
