"""Catch-all routes: index, healthz, port probing + kill.

Port probe / kill live here because they're not about the app registry —
they're a generic "what's listening on this machine" diagnostic. The
listener→app label mapping uses the registry but doesn't mutate it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.webapp.demand_cache import DemandCache
from app.webapp.module_preload import expand_preloads
from app.webapp.route_pools import (
    APP_PROBES,
    MISC_FILES,
    OUTBOUND,
    SESSION_HOST,
    run_on,
)
from app.webapp.routers._helpers import PROJECT_ROOT, STATIC_DIR, maybe_json
from app.webapp.shell_html import assemble_shell, shell_stat_key, trim_shell
from src import instance_role, system_load
from src.agents import detect_agents
from src.app_links import (
    app_url,
    forget_gone_listeners,
    link_host,
    link_host_for_listener,
    listener_scheme,
)
from src.build_info import build_identity, resolve_git_sha
from src.clients import hub_endpoint, hub_health
from src.clients import session as session_client
from src.desktop import session_kind
from src.desktop.browser import is_web_url, open_url
from src.diagnostics import (
    kill_pids,
    list_app_listeners,
    listener_pids,
)
from src.git_utils import resolve_deployed_sha
from src.health_routes import health_router
from src.launching.vscode_workspace import is_vscode_installed
from src.middleware import is_pc_itself
from src.middleware.trust import is_browser_on_this_pc
from src.monitoring import lane_load, launcher_health
from src.monitoring.listeners_sampler import ListenersSampler
from src.monitoring.pc_alerts import AlertGone, ClearedAlerts
from src.registry import load_registry
from src.scanner import pretty_folder_name
from src.session_host_paths import declared_session_host_paths, paths_touched_between
from src.static_bundles.js_bundle import BUNDLE_DIR as JS_BUNDLE_DIR
from src.static_bundles.js_bundle import UNBUNDLED_COOKIE, JsBundle, link_js_bundle
from src.static_versioning import asset_hash_for, rewrite_index_html
from src.stylesheet_bundle import link_bundle
from src.webapp_config import WebappConfig

_log = logging.getLogger(__name__)

router = APIRouter()
# The fleet's standard liveness route (vendored); /api/version stays the app's
# own below because it carries the session-host freshness facts.
router.include_router(health_router(service="launcher", version=False))

_IDENTITY = build_identity()
_GIT_SHA = _IDENTITY["git_sha"]
_BUILT_AT = _IDENTITY["built_at"]
_CLAUDE_MD_PATH = PROJECT_ROOT / "CLAUDE.md"
# How often the snapshot behind /api/version is rebuilt while it is polled. The
# restart recipes poll this route for a changed sha, so the delay stays small.
VERSION_TICK_S = 5.0


def _stamped_index(app: Any, bundled: bool) -> Tuple[str, str]:
    """The hash-stamped index.html and its ETag, re-rendered only on change.

    Every page load used to re-read the 135 KB file and regex-rewrite its
    asset_hashes. The rendered body is cached on the app, keyed on
    the mtime and size of index.html and its view fragments, so an edit on
    disk is still picked up on the next load without a restart; the asset
    hashes are fixed per process, and so are the module-preload links, which
    follow the JS import graph as it was at the first render after a restart.
    ``bundled`` picks the page that loads the ES-module bundle (its preload
    links name the bundle's chunks) over the one that loads ``main.js``'s
    graph module by module; each is cached on its own.
    """
    index_path = STATIC_DIR / "index.html"
    js_bundle = getattr(app.state, "js_bundle", None) if bundled else None
    try:
        key = shell_stat_key(index_path)
        cached = getattr(app.state, "index_cache", None) or {}
        if cached.get(bundled, (None,))[0] == key:
            return cached[bundled][1], cached[bundled][2]
        shell = assemble_shell(index_path)
        if js_bundle is not None:
            shell = link_js_bundle(expand_preloads(shell, STATIC_DIR, _bundle_closure(js_bundle)))
        else:
            shell = expand_preloads(shell, STATIC_DIR)
    except (OSError, ValueError):
        _log.exception("❌ could not assemble index.html")
        raise HTTPException(status_code=500, detail="index.html missing")
    asset_hashes = getattr(app.state, "asset_hashes", {}) or {}
    if getattr(app.state, "stylesheet_bundle", None) is not None:
        shell = link_bundle(shell)
    stamped = trim_shell(rewrite_index_html(shell, asset_hashes))
    etag = '"' + hashlib.sha256(stamped.encode("utf-8")).hexdigest()[:20] + '"'
    app.state.index_cache = {**cached, bundled: (key, stamped, etag)}
    return stamped, etag


def _bundle_closure(js_bundle: JsBundle) -> Callable[[str], List[str]]:
    """The preload closure over the bundle's chunks, as static-dir-relative paths."""
    return lambda module: [f"{JS_BUNDLE_DIR}/{name}" for name in js_bundle.closure(module)]


def _wants_js_bundle(request: Request) -> bool:
    """Whether this page load gets the ES-module bundle: built, and not opted out by cookie."""
    if getattr(request.app.state, "js_bundle", None) is None:
        return False
    return request.cookies.get(UNBUNDLED_COOKIE) != "off"


def _etag_matches(header: str, etag: str) -> bool:
    return any(
        tag.strip().removeprefix("W/") in (etag, "*") for tag in header.split(",")
    )


@router.get("/")
async def index(request: Request) -> Response:
    stamped, etag = _stamped_index(request.app, _wants_js_bundle(request))
    # Force Safari (iPhone PWA especially) to revalidate the HTML on every
    # load. Without this, a stale cached index.html keeps pointing at a
    # `?v=<old hash>` script that no longer exists after a refactor — the
    # page renders the static skeleton but no JS runs. The ETag makes
    # that revalidation a body-less 304 while the page hasn't changed.
    headers = {"Cache-Control": "no-cache, must-revalidate", "ETag": etag}
    if _etag_matches(request.headers.get("if-none-match", ""), etag):
        return Response(status_code=304, headers=headers)
    return HTMLResponse(content=stamped, headers=headers)


@router.get("/api/version")
async def version(request: Request) -> Dict[str, Any]:
    """Build identity: this webapp process's own (stable, cached at module
    load) plus a live staleness check of the session-host on ``:8466``.

    The session-host is deliberately excluded from ``tray.bat --restart``'s
    reclaim sweep (to protect live PTYs), so it can
    keep running code that is days old with nothing else surfacing that —
    a merged fix can sit unapplied on the live session-host indefinitely
    unless something checks for it. ``session_host.stale``
    compares the session-host's own loaded ``git_sha`` (captured once, at
    *its* process start) against ``deployed_sha`` — the repo's resolved
    default remote branch (``origin/HEAD``, normally ``origin/main``),
    resolved fresh on every call. This is **not** ``head_sha`` (below):
    comparing against the *live checkout's current branch tip* instead
    reports a false ``stale_relevant=false`` whenever the primary checkout
    transiently sits on an unrelated feature branch (e.g. a worker occupying
    the tree mid-issue) that never contained the merged fix being checked
    for. ``deployed_sha`` instead tracks what's actually mergeable/shippable
    regardless of what the on-disk checkout happens to be doing right now.
    ``session_host.stale`` is a raw fact — it flips ``true`` after *any* merge
    anywhere in the repo, even one that never touched the paths the
    session-host actually loads. ``session_host.stale_relevant`` scopes
    that: ``true`` only when a declared session-host path (``CLAUDE.md``'s
    ``## session-host`` block) was touched between the loaded sha and
    ``deployed_sha`` — this is the field that should actually drive a restart
    decision. ``session_host: {"reachable": false}`` when the session-host
    can't be reached at all; both ``stale`` and ``stale_relevant`` stay
    ``None`` (never a confident answer) whenever either sha, or the scoped
    diff itself, can't be resolved — e.g. a non-repo test env, an unknown
    host sha, or no resolvable ``origin`` remote. ``session_host.freshness``
    is the same verdict as one declared state (see
    :data:`SESSION_HOST_FRESHNESS_STATES`); prefer it to re-deriving from the
    three fields above, which stay as they are.

    The live part (``head_sha`` and ``session_host``) costs git spawns and a
    session-host round trip, so it is read from a snapshot that the lifespan
    rebuilds every :data:`VERSION_TICK_S` while this route is polled
    (:class:`app.webapp.demand_cache.DemandCache`); an older one is rebuilt
    before it answers. ``age_seconds`` is the snapshot's age.
    """
    asset_hashes = getattr(request.app.state, "asset_hashes", {}) or {}
    facts, age_seconds = await version_cache(request.app).get()
    return {
        "git_sha": _GIT_SHA,
        "built_at": _BUILT_AT,
        "pid": os.getpid(),
        "asset_hash": asset_hash_for(asset_hashes, "styles/base.css") or "",
        "head_sha": facts["head_sha"],
        "session_host": facts["session_host"],
        "age_seconds": age_seconds,
    }


async def _build_version_facts(port: int) -> Dict[str, Any]:
    """The live part of ``/api/version``: the checkout's HEAD, the deployed
    sha and the session-host's identity. The staleness verdict can spawn
    ``git diff``, so it runs off the loop with the rest."""
    head_sha, deployed_sha, host_identity = await asyncio.gather(
        run_on(OUTBOUND, resolve_git_sha),
        run_on(OUTBOUND, resolve_deployed_sha),
        run_on(SESSION_HOST, session_client.identity, port),
    )
    session_host = await run_on(OUTBOUND, session_host_freshness, host_identity, deployed_sha)
    return {"head_sha": head_sha, "session_host": session_host}


def version_cache(app: Any) -> DemandCache[Dict[str, Any]]:
    """The app's ``/api/version`` snapshot (its lifespan keeps it fresh while polled)."""
    cache = getattr(app.state, "version_cache", None)
    if cache is None:
        cache = app.state.version_cache = DemandCache(
            "GET /api/version",
            lambda: _build_version_facts(app.state.webapp_config.session_host_port),
            tick_s=VERSION_TICK_S,
            max_age_s=3 * VERSION_TICK_S,
        )
    return cache


# The one declared value set of ``session_host.freshness``; every state the
# (reachable, stale, stale_relevant) triple can encode maps to exactly one.
SESSION_HOST_FRESHNESS_STATES = (
    "unreachable", "unknown", "fresh", "stale-irrelevant", "stale-relevant", "stale-unknown",
)


def _freshness_state(
    reachable: bool, stale: Optional[bool], stale_relevant: Optional[bool]
) -> str:
    """Collapse the triple into one of :data:`SESSION_HOST_FRESHNESS_STATES`.

    ``unknown`` (a sha could not be resolved) and ``stale-unknown`` (the shas
    differ but the scoped diff could not run) are their own states, never
    folded into ``fresh``.
    """
    if not reachable:
        return "unreachable"
    if stale is None:
        return "unknown"
    if not stale:
        return "fresh"
    if stale_relevant is None:
        return "stale-unknown"
    return "stale-relevant" if stale_relevant else "stale-irrelevant"


def session_host_freshness(
    identity: Optional[Dict[str, Any]], deployed_sha: str
) -> Dict[str, Any]:
    """``{"reachable", "git_sha", "started_at", "stale", "stale_relevant",
    "freshness"}``
    from the session-host's own
    ``/healthz`` body and the repo's resolved ``deployed_sha`` (its default
    remote branch tip, e.g. ``origin/main`` — not the live checkout's current
    branch, which can transiently point anywhere).

    ``stale`` is ``None`` (unknown, not "not stale") whenever either SHA is
    unresolvable — an unreachable host or a failed ``git`` lookup must never
    read as a false "up to date". ``stale_relevant`` narrows ``stale`` to
    whether a declared session-host path was actually touched between the two
    shas: ``False`` when the shas match (nothing stale, so nothing relevant),
    and ``None`` when ``stale`` itself is unknown, or the scoped diff can't be
    resolved (e.g. the host sha isn't in local git history) — never a
    confident "unaffected" when the comparison couldn't actually run.

    ``freshness`` folds the three verdict fields into one declared state
    (:func:`_freshness_state`) so a reader does not re-derive it from the triple.
    """
    if identity is None:
        return {
            "reachable": False, "git_sha": None, "started_at": None,
            "stale": None, "stale_relevant": None,
            "freshness": _freshness_state(False, None, None),
        }
    host_sha = identity.get("git_sha")
    stale: Optional[bool] = None
    stale_relevant: Optional[bool] = None
    if host_sha and host_sha != "unknown" and deployed_sha and deployed_sha != "unknown":
        stale = host_sha != deployed_sha
        stale_relevant = (
            False if not stale else _session_host_path_relevance(host_sha, deployed_sha)
        )
    return {
        "reachable": True,
        "git_sha": host_sha,
        "started_at": identity.get("started_at"),
        "stale": stale,
        "stale_relevant": stale_relevant,
        "freshness": _freshness_state(True, stale, stale_relevant),
    }


def session_host_against_webapp(port: int) -> Dict[str, Any]:
    """:func:`session_host_freshness` measured against the build this webapp loaded."""
    return session_host_freshness(session_client.identity(port), _GIT_SHA)


def _session_host_path_relevance(host_sha: str, deployed_sha: str) -> Optional[bool]:
    """Whether the diff between ``host_sha`` and ``deployed_sha`` touched a
    declared session-host path (``CLAUDE.md``'s ``## session-host`` block).

    ``None`` when the declaration can't be parsed or the diff can't be
    resolved — see :func:`src.session_host_paths.paths_touched_between`.
    """
    paths = declared_session_host_paths(_CLAUDE_MD_PATH)
    if not paths:
        return None
    return paths_touched_between(PROJECT_ROOT, host_sha, deployed_sha, paths)


@router.get("/api/terminal-themes")
async def terminal_themes() -> Dict[str, Any]:
    """User-tunable xterm theme overrides, VS Code-style.

    Reads the machine-local ``webapp/terminal-themes.json`` — per-mode
    xterm theme keys plus an optional ``minimumContrastRatio`` knob, e.g.
    ``{"light": {"background": "#fbf5e9", "minimumContrastRatio": 5}}`` —
    which terminal.js deep-merges over its built-in palettes at boot.
    Missing or invalid file → empty overrides, never an error (the
    built-ins are always a complete theme). See
    ``webapp/terminal-themes.sample.json`` for the shape.
    """
    path = PROJECT_ROOT / "webapp" / "terminal-themes.json"
    if not path.exists():
        return {"themes": {}}
    try:
        import json as _json

        data = _json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("terminal-themes.json must be a JSON object")
        return {"themes": data}
    except (OSError, ValueError) as exc:
        _log.warning("⚠️ terminal-themes.json unreadable — ignored: %s", exc)
        return {"themes": {}}


@router.get("/api/agents")
async def agents() -> Dict[str, Any]:
    """Coding agents the launcher can spawn, each with a live PATH check.

    The Coding tab uses ``available`` to disable an agent's per-tile
    launch button (with a hover hint) when its CLI isn't installed.

    ``vscode_available`` rides along for the row's VS Code button.
    It is detected the same way but is *not* an agent — it opens a GUI
    editor, not a PTY session, so it has no entry in ``src.agents``. One
    already-polled endpoint beats a second fetch for a single boolean.
    """
    return {"agents": detect_agents(), "vscode_available": is_vscode_installed()}


@router.get("/api/system/load")
async def system_load_reading(request: Request) -> Dict[str, Any]:
    """The page header's CPU reading, and under ``launcher`` the facts behind its
    health light. ``cpu`` is the hub's machine reading (briefly cached), behind
    both the header's percent and the Sessions card's CPU section; the rest is
    cached here, never a scan on request. A read also keeps the samplers awake."""
    launcher = launcher_health.payload(launcher_health_sampler(request.app).read())
    cpu = await run_on(OUTBOUND, _machine_cpu, request.app.state.webapp_config)
    return {**lane_load.header_reading(system_load.read(), cpu), "launcher": launcher}


def _machine_cpu(cfg: WebappConfig) -> Dict[str, Any]:
    """The hub's whole-machine CPU split by owner, or ``unknown``."""
    try:
        return lane_load.machine(hub_endpoint.resolve(str(cfg.llm_hub_url or "")).url)
    except Exception as exc:
        _log.warning("⚠️ machine CPU unavailable: %s", exc.__class__.__name__)
        return {"state": "unknown", "percent": None, "owners": None}


def launcher_health_sampler(app: Any) -> ListenersSampler[Dict[str, Any]]:
    """The app's launcher-health sampler (its lifespan ticks it while polled)."""
    sampler = getattr(app.state, "launcher_health_sampler", None)
    if sampler is None:
        sampler = app.state.launcher_health_sampler = launcher_health.build_sampler(
            lambda: app.state.webapp_config
        )
    return sampler


def cleared_alerts(app: Any) -> ClearedAlerts:
    """The PC load alerts cleared on this machine."""
    cleared = getattr(app.state, "cleared_alerts", None)
    if cleared is None:
        cleared = app.state.cleared_alerts = ClearedAlerts()
    return cleared


def hub_health_sampler(app: Any) -> ListenersSampler[Dict[str, Any]]:
    """The app's hub machine-health sampler (its lifespan ticks it while polled).
    The saved hub URL is read from the app's config at each fetch."""
    sampler = getattr(app.state, "hub_health_sampler", None)
    if sampler is None:
        sampler = app.state.hub_health_sampler = hub_health.build_sampler(
            lambda: getattr(app.state.webapp_config, "llm_hub_url", ""),
            cleared=cleared_alerts(app),
        )
    return sampler


def _health_payload(app: Any) -> Dict[str, Any]:
    reading = hub_health_sampler(app).read()
    out = cleared_alerts(app).view(reading.value) if reading.value is not None else hub_health.unavailable(
        reading.reason or "error", reading.detail)
    out["age_seconds"] = reading.age_seconds
    return out


@router.get("/api/system/health")
async def system_health_verdict(request: Request) -> Dict[str, Any]:
    """The hub's machine health beside the CPU reading: ``ok`` / ``watch`` /
    ``act`` / ``unknown``, with the ports, commit and disk rows when the hub
    measured them.

    A read never reaches the hub: a background sampler keeps the answer (one
    bounded fetch per 30 s while this is polled) and this returns it with its
    age. No hub saved or found, an unreachable or hung hub, an answer that is not a verdict,
    a fetch still warming up and one gone stale are all ``unknown`` with a
    ``why``, never ``ok``. An alert the owner cleared no longer counts
    (:mod:`src.monitoring.pc_alerts`).
    """
    return _health_payload(request.app)


@router.post("/api/system/health/clear")
async def clear_system_health_alert(request: Request) -> Dict[str, Any]:
    """Clear one alert (``{"id": ...}``, from the verdict's ``alerts``) and return
    the verdict without it. Token-gated: it changes only what the window shows."""
    body = await maybe_json(request)
    alert_id = body.get("id") if isinstance(body, dict) else None
    if not isinstance(alert_id, str) or not alert_id:
        raise HTTPException(status_code=400, detail="id is required")
    reading = hub_health_sampler(request.app).read()
    try:
        await run_on(MISC_FILES, cleared_alerts(request.app).clear, reading.value, alert_id)
    except AlertGone:
        raise HTTPException(status_code=409, detail="that alert is not in the current reading") from None
    except OSError as exc:
        _log.warning("⚠️ PC load alert clear not saved: %s", exc.__class__.__name__)
        raise HTTPException(status_code=500, detail="the clear could not be saved") from exc
    return _health_payload(request.app)


def _is_this_pc(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return is_browser_on_this_pc(host, request.headers)


@router.get("/api/desktop-session")
async def desktop_session(request: Request) -> Dict[str, Any]:
    """Whether the PC's interactive session is a Remote Desktop one.

    ``state`` is ``remote`` / ``local`` / ``unknown`` (never guessed), and
    ``this_pc`` says whether the caller is a browser on this PC: only that
    browser's mic is the one a Remote Desktop session lacks, so a phone or
    another computer keeps the generic message. The page shows the hint only
    for ``remote`` plus ``this_pc``.
    """
    state = await run_on(OUTBOUND, session_kind.read)
    return {"state": state, "this_pc": _is_this_pc(request)}


@router.post("/api/open-url")
async def open_link_on_pc(request: Request) -> Dict[str, Any]:
    """Open a link from Chat or a transcript in the PC's browser.

    Only the PC itself may ask: the page calls this when it is running on the
    PC (a loopback connection, or a session's mirror window), so the link
    lands in Chrome rather than in Edge, the browser hosting the page. A
    laptop or the phone over the tailnet keeps opening links itself; opening
    them on the PC would put the page in front of nobody. ``http``/``https``
    only.
    """
    host = request.client.host if request.client else ""
    if not is_pc_itself(host, request.headers):
        raise HTTPException(status_code=403, detail="links open on the PC only for the PC itself")
    body = await maybe_json(request)
    url = str((body or {}).get("url") or "").strip()
    if not is_web_url(url):
        raise HTTPException(status_code=400, detail="only http(s) links")
    # A disposable instance never opens anything on the desktop.
    if instance_role.is_disposable():
        _log.info("ℹ️ open-url: disposable instance, not opening a browser")
        return {"opened": False, "browser": "none"}
    cfg: WebappConfig = request.app.state.webapp_config
    browser = await run_on(OUTBOUND, open_url, url, cfg.desktop_browser)
    return {"opened": True, "browser": browser}


def _listener_rows(app: Any) -> List[Dict[str, Any]]:
    """One scan: every app-server listener as a response row.

    Blocking (the listener scan, the registry file, a scheme probe per new listener), so it
    runs only on the sampler's own thread, never per request. A row carries its
    ``scheme`` and bound ``addresses``; the route turns those into the
    caller's ``url``. Raises ``ListenerScanUnavailable`` when the scan could
    not see every listener.
    """
    cfg: WebappConfig = app.state.webapp_config
    dir_names = _registered_dir_names()
    owners = list_app_listeners()
    pid_to_port = {o.pid: o.port for o in owners}
    forget_gone_listeners({(o.pid, o.port) for o in owners})
    return [_listener_row(owner, dir_names, pid_to_port, cfg) for owner in owners]


SESSION_HOST_LABEL = "Session host"


def _listener_row(
    owner: Any, dir_names: Dict[str, str], pid_to_port: Dict[int, int], cfg: WebappConfig,
) -> Dict[str, Any]:
    """One listener as a response row.

    The configured session host is named for what it is: its working folder
    would otherwise name it after the app. The scan skips the webapp's own
    process, so it stays a top-level row.
    """
    is_session_host = owner.port == cfg.session_host_port
    return {
        "port": owner.port,
        "pid": owner.pid,
        "name": owner.name,
        "exe": owner.exe,
        "cmdline": owner.cmdline_str(),
        "app": SESSION_HOST_LABEL if is_session_host else _app_label_for_dir(owner.cwd, dir_names),
        # When this listener is a helper service the UI nests it under
        # the parent app's row instead of duplicating the app name.
        "parent_port": pid_to_port.get(owner.parent_pid) if owner.parent_pid else None,
        "service": SESSION_HOST_LABEL if is_session_host else _service_label(owner.cmdline),
        "role": "session-host" if is_session_host else "",
        "scheme": listener_scheme(owner.pid, owner.port),
        "addresses": owner.addresses,
    }


def _with_urls(request: Request, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The cached rows with the URL this caller's Open uses; the cache is not touched."""
    host = link_host(request, request.app.state.app_config.tailnet_host)
    out = []
    for row in rows:
        row = dict(row)
        link_to, row["this_pc_only"] = link_host_for_listener(
            request, host, row["port"], row.pop("addresses")
        )
        row["url"] = app_url(link_to, row.pop("scheme"), row["port"])
        if row["role"] == "session-host":
            # Loopback is its intended bind and it serves no page: never an Open link or a this-PC-only tail.
            row["url"], row["this_pc_only"] = None, False
        out.append(row)
    return out


def listeners_sampler(app: Any) -> ListenersSampler[List[Dict[str, Any]]]:
    """The app's port-listeners sampler (its lifespan ticks it while polled)."""
    sampler = getattr(app.state, "listeners_sampler", None)
    if sampler is None:
        sampler = app.state.listeners_sampler = ListenersSampler(lambda: _listener_rows(app))
    return sampler


@router.get("/api/ports/probe")
async def probe_ports(request: Request) -> Dict[str, Any]:
    """Every LISTEN socket owned by a python/streamlit process, from the cache.

    Streamlit auto-increments its port past 8501, so a fixed port list misses
    apps — the sampler enumerates listeners dynamically. Each is labelled with
    the app it belongs to (matched on the process's working directory) so you
    know what you're killing, and carries the ``url`` its row's Open uses.

    A read never scans: a background sampler keeps the snapshot (the scan costs
    seconds on a slow box). ``listeners`` is ``null`` with a ``reason``
    (``warming``, ``overrun``, ``error``, ``unavailable``, ``stale``) when no
    trustworthy snapshot exists, never an empty list; ``age_seconds`` is the
    snapshot's age.
    """
    reading = listeners_sampler(request.app).read()
    return {
        "listeners": None if reading.value is None else _with_urls(request, reading.value),
        "reason": reading.reason,
        "detail": reading.detail,
        "age_seconds": reading.age_seconds,
    }


@router.post("/api/ports/{port}/kill")
async def kill_port(port: int) -> Dict[str, Any]:
    if port < 1 or port > 65535:
        raise HTTPException(status_code=400, detail="port out of range")
    # One listener scan, off the loop; this process is never a target.
    found = await run_on(APP_PROBES, listener_pids, port)
    if found is None:
        raise HTTPException(status_code=503, detail="could not read the socket table, so nothing was stopped")
    pids = [pid for pid in found if pid != os.getpid()]
    if not pids:
        return {"port": port, "killed": [], "detail": "nothing was listening"}
    killed, errors = await run_on(OUTBOUND, kill_pids, pids)
    return {"port": port, "killed": killed, "errors": errors}


# --------------------------------------------------------------- helpers


def _norm_dir(path: str) -> str:
    try:
        return str(Path(path).resolve()).lower()
    except (OSError, ValueError):
        return (path or "").lower()


def _registered_dir_names() -> Dict[str, str]:
    """Map every registered app's directory → display name.

    For bat-based apps the directory is the bat's parent; for
    claude-code apps it's the project dir. Used to label a running
    listener with the app it belongs to.
    """
    registry = load_registry()
    mapping: Dict[str, str] = {}
    for app_entry in registry.apps:
        if app_entry.project_dir:
            mapping[_norm_dir(app_entry.project_dir)] = app_entry.name
        if app_entry.bat_path:
            mapping[_norm_dir(str(Path(app_entry.bat_path).parent))] = app_entry.name
    return mapping


def _service_label(cmdline: List[str]) -> str:
    """Concise label for a (child) service from its command line.

    Generic across apps: the ``-m <module>`` target if present, else the
    first ``.py`` script's basename, else "". Used as the nested row's name
    so a helper reads as e.g. "src.tts_server" rather than repeating the
    parent app's name.
    """
    if not cmdline:
        return ""
    for i, tok in enumerate(cmdline):
        if tok == "-m" and i + 1 < len(cmdline):
            return cmdline[i + 1]
    for tok in cmdline[1:]:
        if tok.endswith(".py"):
            return Path(tok).name
    return ""


def _app_label_for_dir(cwd: str, dir_names: Dict[str, str]) -> str:
    """Best-effort app name for a process working directory.

    A registered app wins; otherwise the directory's own folder name
    (prettified) so an unregistered listener is still identifiable.
    """
    if not cwd:
        return ""
    name = dir_names.get(_norm_dir(cwd))
    if name:
        return name
    return pretty_folder_name(Path(cwd))
