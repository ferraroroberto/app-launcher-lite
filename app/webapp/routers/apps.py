"""Unified app registry — scan, add, rename, remove, launch.

`/api/apps` enriches tunnel-kind entries with a server-side /healthz
probe, behind a short TTL cache so the SPA's 4 s poll doesn't hammer
the sibling tunnels.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.webapp.route_pools import APP_PROBES, OUTBOUND, run_on
from app.webapp.routers._helpers import (
    audit_off_loop,
    audit_session_start_and_maybe_mirror,
    client_ip,
    ensure_copilot_remote,
    maybe_json,
    requested_launch_context,
    requested_launch_effort,
    safe_int,
    spawn_launcher_session,
    spawn_session_or_400,
)
from app.webapp.routers.conversation_link import (
    conversation_launch_lock,
    refuse_unless_resumable_here,
)
from src import agents, app_runtime, audit
from src.app_config import AppConfig
from src.app_links import app_url, link_host, link_host_for_listener, port_addresses
from src.diagnostics import (
    detect_local_scheme,
    kill_process_tree,
    listening_port_for_pid_tree,
)
from src.git_upstream import launch_refusal
from src.launching import app_refresh, launch_requests
from src.launching.flags import (
    build_copilot_flags,
    build_resume_flags,
    unknown_model_detail,
)
from src.launching.launcher import (
    TRAY_RESTART_TIMEOUT_SECONDS,
    open_local_terminal_window,
    restart_tray_bat,
    spawn_bat,
    spawn_claude_session,
)
from src.launching.presets import OPEN_MODEL_AGENTS
from src.registry import (
    AmbiguousAppId,
    AppEntry,
    decorate_for_api,
    discover_new,
    get_by_id,
    live_claude_code_entries,
    load_registry,
    persist_additions,
    remove_by_id,
    rename_by_id,
    set_autostart_by_id,
)
from src.scanner import KIND_CLAUDE_CODE, KIND_TRAY, KIND_TUNNEL, git_status
from src.session_view import conversation_link
from src.team_mirror import forge
from src.webapp_config import (
    WebappConfig,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# Launch-flag dispatch for the agents without a catalog model: Copilot, whose
# per-launch model, effort and context come from a launch preset (every one
# optional: none keeps the saved Copilot settings). Builders take the keywords
# `model_override`, `effort_override`, `context_override`. Module level so the
# coverage contract is a fact a test can check:
# `tests/unit/launching/test_apps_launch_dispatch.py` fails when a registered
# agent has no builder, which is otherwise a KeyError on the first launch.
_NO_MODEL_FLAG_BUILDERS = {
    "copilot": build_copilot_flags,
}

# The per-launch model values each agent's flag builder actually honours.
# Which agents belong here is NOT a judgement made at this line: it
# is `Agent.per_launch_model` in `src/agents.py`, the registry that already
# owns every other per-agent capability, and `tests/test_apps_launch_dispatch`
# fails when this table and that flag disagree in either direction.
# So both keyed lookups below are direct indexing, not `.get()` - a drift is
# caught by the test, never smuggled past the route as a skipped check.
_LAUNCH_MODEL_CATALOG: Dict[str, Any] = {}


def _mini_root(cfg: WebappConfig) -> Optional[Path]:
    """The configured mini apps folder, or ``None`` when none is set."""
    raw = (cfg.mini_apps_root or "").strip()
    return Path(raw) if raw else None


@contextmanager
def _refuse_ambiguous_id() -> Iterator[None]:
    """Turn a by-id lookup that matched several rows into a 409 with its reason."""
    try:
        yield
    except AmbiguousAppId as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _claude_code_entries(cfg: WebappConfig) -> List[AppEntry]:
    """Live claude-code rows from the configured projects directory."""
    return live_claude_code_entries(
        Path(cfg.projects_dir), list(cfg.projects_ignore)
    )


@router.get("/api/apps")
async def get_apps(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    registry = load_registry()
    # claude-code rows are computed live from `projects_dir`; the
    # bat-based kinds come from the persisted registry. Any stale
    # claude-code row left in an older apps.json is ignored.
    bat_entries = [a for a in registry.apps if a.kind != KIND_CLAUDE_CODE]
    decorated = [
        decorate_for_api(a) for a in _claude_code_entries(cfg) + bat_entries
    ]
    # Health for tunnel apps is probed here, server-side — the SPA
    # can't probe a sibling's /healthz from the browser (cross-origin,
    # no CORS headers, every probe would fail).
    tunnel_urls = [
        d["tunnel_url"]
        for d in decorated
        if d.get("kind") == KIND_TUNNEL and d.get("tunnel_url")
    ]
    health = await _health_for(tunnel_urls) if tunnel_urls else {}
    for d in decorated:
        if d.get("kind") == KIND_TUNNEL:
            d["health"] = health.get(d.get("tunnel_url"))
    # Mark which live coding rows the user has starred. Bat-
    # based kinds never carry the flag — favorites are a Coding-tab concept.
    favorites = set(cfg.coding_favorites)
    for d in decorated:
        if d.get("kind") == KIND_CLAUDE_CODE:
            d["is_favorite"] = d.get("id") in favorites
            # The Projects card's section: the rule Team mirrors groups by.
            d["forge"] = forge.source_of(d.get("repo_url"), cfg.gitlab_host)
        else:
            # The row's Refresh control only shows where the route would not
            # refuse on sight: the launcher's own bat never offers it.
            bat = d.get("bat_path")
            d["refreshable"] = bool(bat) and not app_refresh.is_launcher_bat(Path(bat))
    return {
        "scan_root": registry.scan_root,
        # The Mini apps fold shows while a folder is set; rows already in the
        # registry keep it up after the folder is cleared.
        "mini_apps_enabled": _mini_root(cfg) is not None,
        "apps": decorated,
    }


@router.post("/api/apps/scan")
async def scan_apps(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    registry = load_registry()
    # Walking the apps_scan_root tree is blocking I/O — keep it off the
    # event loop so the /api/apps 4 s poll and any concurrent request
    # stays responsive while a scan runs.
    new = await run_on(APP_PROBES,
        discover_new,
        scan_root=Path(cfg.apps_scan_root),
        existing=registry,
        mini_root=_mini_root(cfg),
    )
    return {"new": [decorate_for_api(a) for a in new]}


@router.post("/api/apps/save")
async def save_apps(request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    cfg: WebappConfig = request.app.state.webapp_config
    selected_ids = set(body.get("ids") or [])
    if not selected_ids:
        raise HTTPException(status_code=400, detail="no ids provided")

    registry = load_registry()
    # Same apps_scan_root walk as scan_apps above — off the event loop for
    # the same reason.
    candidates = await run_on(APP_PROBES,
        discover_new,
        scan_root=Path(cfg.apps_scan_root),
        existing=registry,
        mini_root=_mini_root(cfg),
    )
    keep = [c for c in candidates if c.id in selected_ids]
    added = persist_additions(registry, keep, Path(cfg.apps_scan_root))
    return {"added": [decorate_for_api(a) for a in added]}


@router.patch("/api/apps/{app_id}")
async def patch_app(app_id: str, request: Request) -> Dict[str, Any]:
    """Rename and/or flip the autostart flag of a tray or mini app.

    Each field is independent — an autostart toggle posts
    ``{"autostart": bool}`` alone, with no ``name`` in the body at all.
    """
    body = await maybe_json(request)
    registry = load_registry()
    entry = None

    if "name" in body:
        new_name = str(body.get("name") or "").strip()
        if not new_name:
            raise HTTPException(status_code=400, detail="name is required")
        with _refuse_ambiguous_id():
            entry = rename_by_id(registry, app_id, new_name)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"unknown app {app_id}")

    if "autostart" in body:
        with _refuse_ambiguous_id():
            entry = set_autostart_by_id(registry, app_id, bool(body.get("autostart")))
        if entry is None:
            raise HTTPException(status_code=404, detail=f"unknown app {app_id}")

    if entry is None:
        raise HTTPException(
            status_code=400, detail="name or autostart is required"
        )
    return {"app": decorate_for_api(entry)}


@router.delete("/api/apps/{app_id}")
async def delete_app(app_id: str) -> Dict[str, Any]:
    registry = load_registry()
    with _refuse_ambiguous_id():
        removed = remove_by_id(registry, app_id)
    if removed is None:
        raise HTTPException(status_code=404, detail=f"unknown app {app_id}")
    return {"removed": removed.id}


@router.post("/api/apps/{app_id}/launch")
async def launch_app(app_id: str, request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    registry = load_registry()
    # claude-code rows aren't persisted — resolve them against the live
    # directory scan first; bat-based rows come from the registry.
    entry = next((e for e in _claude_code_entries(cfg) if e.id == app_id), None)
    if entry is None:
        with _refuse_ambiguous_id():
            entry = get_by_id(registry, app_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown app {app_id}")

    # claude-code (the Coding tab): two launch modes (chosen by the
    # request body's `mode`) and one of the registered coding agents
    # (`agent`). "pty" (default) = a launcher-owned PTY session streamed
    # to and driven from the phone. "remote" = a detached console window
    # on the PC the session-host only tracks (listed + killable but not
    # streamed). `agent` must be a key in `agents.AGENTS` (see
    # `src/agents.py` for the full set).
    if entry.kind == KIND_CLAUDE_CODE:
        body = await maybe_json(request)
        request_id = body.get("request_id")
        resume_id = _resume_id(body)
        if resume_id is None:
            return await _launch_coding_by_request(entry, cfg, request, request_id)
        # A named conversation is started at most once: the live check and
        # the spawn run under one lock per conversation, so a double click (or
        # two devices) finds the first launch's session instead of a second.
        async with conversation_launch_lock(resume_id):
            await refuse_unless_resumable_here(cfg, entry, resume_id)
            return await _launch_coding_by_request(entry, cfg, request, request_id)

    # everything else: a fresh CMD window running the bat. `stealth` picks the Apps tab's 🚫👁 button
    # instead of its ⚡ one — same bat, same process shape, no console window on screen. Absent or false keeps
    # the visible window, so a phone still serving an older cached PWA bundle
    # (which posts no body at all) launches exactly as it always did.
    if not entry.bat_path:
        raise HTTPException(
            status_code=400, detail=f"app entry {entry.id} has no bat_path"
        )
    body = await maybe_json(request)
    stealth = bool(body.get("stealth"))
    try:
        _spawn_and_track(entry, stealth)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "launched": entry.id,
        "name": entry.name,
        "kind": entry.kind,
        "stealth": stealth,
    }


def _resume_id(body: Dict[str, Any]) -> Optional[str]:
    """The Copilot conversation a launch names in ``resume_id``, ``None`` for
    none; 400 for anything that is not a conversation id."""
    raw = body.get("resume_id")
    if raw in (None, ""):
        return None
    resume_id = conversation_link.normalize_id(raw)
    if resume_id is None:
        raise HTTPException(status_code=400, detail="resume_id must be a Copilot conversation id")
    return resume_id


async def _launch_coding_by_request(
    entry: AppEntry, cfg: WebappConfig, request: Request, request_id: Any,
) -> Any:
    if request_id is None:
        return await _launch_coding(entry, cfg, request)
    return await _launch_coding_once(entry, cfg, request, request_id)


def _launch_requests(state: Any) -> launch_requests.LaunchRequests:
    """The webapp's one launch-request registry, made on first use."""
    registry = getattr(state, "launch_requests", None)
    if registry is None:
        registry = state.launch_requests = launch_requests.LaunchRequests()
    return registry


async def _launch_coding_once(
    entry: AppEntry, cfg: WebappConfig, request: Request, request_id: Any,
) -> Any:
    """A Coding launch that a repeat with the same ``request_id`` never opens twice.

    The spawn runs in a task the slot holds and the handler only waits on it
    shielded, so a caller that times out and disconnects still leaves the
    finished session in the slot for its repeat or its poll to find.
    """
    if not launch_requests.valid_request_id(request_id):
        raise HTTPException(status_code=400, detail="request_id must be 1-64 letters, digits, '-' or '_'")
    slot, new = _launch_requests(request.app.state).claim(entry.id, request_id)
    if new:
        logger.info(f"ℹ️ launch {entry.id}: request {request_id[:12]} claimed")
        slot.task = asyncio.ensure_future(_fill_launch_slot(slot, _launch_coding(entry, cfg, request)))
        await asyncio.shield(slot.task)
    else:
        logger.info(f"ℹ️ launch {entry.id}: request {request_id[:12]} repeated while {slot.state}")
    return _launch_slot_answer(slot, request_id, resumed=not new)


async def _fill_launch_slot(slot: launch_requests.LaunchSlot, launch: Any) -> None:
    """Await ``launch`` and record its outcome in ``slot``; never raises.

    Anything but an HTTP refusal is recorded as a 500: the spawn may or may not
    have happened, which the caller reads as unconfirmed, never as refused."""
    try:
        slot.response = await launch
        slot.state = launch_requests.DONE
    except HTTPException as exc:
        slot.state, slot.status, slot.detail = launch_requests.FAILED, exc.status_code, str(exc.detail)
    except Exception as exc:  # noqa: BLE001 -- the slot must settle whatever the spawn raised
        logger.warning(f"⚠️ launch request failed unexpectedly: {exc.__class__.__name__}: {exc}")
        slot.state, slot.status, slot.detail = launch_requests.FAILED, 500, f"{exc.__class__.__name__}: {exc}"


def _launch_slot_answer(slot: launch_requests.LaunchSlot, request_id: str, resumed: bool) -> Any:
    """The launch route's answer from a slot: the launch body, 202 while pending, or its refusal."""
    if slot.state == launch_requests.PENDING:
        return JSONResponse(status_code=202, content={"request_id": request_id, **slot.as_dict()})
    if slot.state == launch_requests.FAILED:
        raise HTTPException(status_code=slot.status or 500, detail=slot.detail)
    return {**(slot.response or {}), "request_id": request_id, "resumed": resumed}


@router.get("/api/apps/{app_id}/launch/{request_id}")
async def launch_request_state(app_id: str, request_id: str, request: Request) -> Dict[str, Any]:
    """Where a request-id launch stands: ``pending``, ``done`` with its
    session, or ``failed`` with the status and detail it was refused with.
    404 when this process has no such request, which is unknown, not "nothing launched"."""
    slot = _launch_requests(request.app.state).get(app_id, request_id)
    if slot is None:
        raise HTTPException(status_code=404, detail="unknown launch request")
    return {"request_id": request_id, **slot.as_dict()}


def _spawn_and_track(entry: AppEntry, stealth: bool) -> None:
    """Spawn an app's bat and record the instance, unless it is a tray."""
    pid = spawn_bat(Path(entry.bat_path), stealth=stealth)
    # A tray.bat hands its real long-lived process off to
    # tray_lifecycle.ps1's `Start-Process`, then that PowerShell hop exits —
    # so the pythonw.exe tray is never a live descendant of spawn_bat's own
    # PID by the time anything polls for it (verified empirically: Running
    # apps showed "binding…" forever and duplicate ghost rows on repeat
    # taps). Tracking it here would offer a port/URL that never resolves
    # and a Stop button that can't reach the real process either — so a
    # tray launch isn't tracked at all; Port listeners already resolves it
    # correctly once it's actually up.
    # A `None` pid launched but could not be identified (spawn_bat logged it);
    # there is no process to track.
    if entry.kind != KIND_TRAY and pid is not None:
        app_runtime.record_spawn(entry.id, entry.name, entry.kind, pid)


def _behind_refusal(project_dir: Path) -> Optional[str]:
    status = git_status(project_dir)
    return launch_refusal(project_dir, status.default_branch) if status.is_git else None


async def _refuse_if_behind(entry: AppEntry, body: Dict[str, Any]) -> None:
    """409 when the repo's default branch is behind its remote.

    Work started on a stale checkout surfaces only at push time, so the
    launch waits for a pull. ``ignore_behind`` is the client's explicit
    "Launch anyway", offered only when a pull cannot run (dirty, off the
    default branch, diverged).
    """
    if body.get("ignore_behind"):
        return
    refusal = await run_on(OUTBOUND, _behind_refusal, Path(entry.project_dir))
    if refusal:
        raise HTTPException(status_code=409, detail=f"{entry.name}: {refusal}")


async def _launch_coding(entry: AppEntry, cfg: WebappConfig, request: Request) -> Dict[str, Any]:
    """Launch a Coding-tab row as a PTY session or a detached console."""
    if not entry.project_dir:
        raise HTTPException(
            status_code=400,
            detail=f"claude-code entry {entry.id} has no project_dir",
        )
    body = await maybe_json(request)
    mode = str(body.get("mode") or "pty").strip().lower()
    agent = str(body.get("agent") or agents.DEFAULT_AGENT).strip().lower()
    # Resume: reopen the agent's own native session picker.
    # It swaps the normal flags for the agent's resume invocation but
    # honours the requested `mode`: with Detached on, the
    # picker renders in the detached console window; with Detached off it
    # streams to the phone over a PTY. Resume no longer forces a PTY.
    resume = bool(body.get("resume"))
    # A conversation the route already checked (``_resume_id``): the resume
    # token then names it, so no picker renders.
    resume_id = _resume_id(body) or ""
    requested_model = str(body.get("model") or "").strip()
    # Phone's real terminal size: a pty session spawns at
    # these dimensions so a ratatui TUI's first frame isn't cut. Absent
    # (older client, or remote mode) → the legacy 40×120 default.
    rows = safe_int(body, "rows", 40)
    cols = safe_int(body, "cols", 120)
    if agent not in agents.AGENTS:
        raise HTTPException(
            status_code=400, detail=f"unknown agent: {agent}"
        )
    # Checked server-side as defence-in-depth behind the Coding tab's
    # already-disabled button: a missing CLI is a clear 400, not a dead PTY.
    if not agents.is_installed(agent):
        raise HTTPException(
            status_code=400,
            detail=f"{agents.AGENTS[agent].label} is not installed",
        )
    await _refuse_if_behind(entry, body)
    model_value = _validated_launch_model(agent, requested_model, cfg)
    effort = requested_launch_effort(body, agent, model_value)
    context = requested_launch_context(body, agent)
    flags = _coding_flags(cfg, agent, resume, model_value, effort, context, resume_id)

    if mode == "remote":
        await ensure_copilot_remote(cfg, agent)
        session = await spawn_session_or_400(
            spawn_claude_session,
            Path(entry.project_dir),
            entry.name,
            flags,
            cfg.session_host_port,
            "remote",
            agent,
        )
        sid = str(session.get("session_id") or "")
        await audit_off_loop(
            audit.audit_event,
            "remote_launch",
            session=sid,
            agent=agent,
            name=entry.name,
            project=entry.project_dir,
            client=client_ip(request),
        )
        return {
            "launched": entry.id,
            "name": entry.name,
            "kind": entry.kind,
            "agent": agent,
            "mode": "remote",
            "session": session,
            **({"effort": effort} if effort else {}),
        }

    session, sid = await spawn_launcher_session(
        spawn_claude_session, cfg,
        project_dir=Path(entry.project_dir), name=entry.name,
        flags=flags, agent=agent, rows=rows, cols=cols,
    )
    await audit_session_start_and_maybe_mirror(
        cfg, request, body,
        sid=sid, agent=agent, name=entry.name, project=entry.project_dir,
        resume=resume, audit_mod=audit, mirror_fn=open_local_terminal_window,
    )
    return {
        "launched": entry.id,
        "name": entry.name,
        "kind": entry.kind,
        "agent": agent,
        "mode": "pty",
        "session": session,
        **({"effort": effort} if effort else {}),
    }


def _validated_launch_model(agent: str, requested_model: str, cfg: WebappConfig) -> str:
    """The model value of a Coding launch's ``provider:value`` pick, ``""``
    for none; 400 when it names another agent, an agent that takes no
    per-launch model, or a value outside the agent's catalog (for Copilot,
    the install's ``copilot_models``)."""
    if not requested_model:
        return ""
    provider, separator, model_value = requested_model.partition(":")
    if not separator or provider != agent:
        raise HTTPException(
            status_code=400,
            detail=f"model {requested_model!r} does not belong to {agent}",
        )
    # Copilot's model is per install: a launch preset sends an id from the
    # `copilot_models` list the pickers offer, never one from a catalog here.
    if agent in OPEN_MODEL_AGENTS:
        if model_value not in cfg.copilot_models:
            raise HTTPException(status_code=400, detail=unknown_model_detail(model_value))
        return model_value
    # The prefix match alone misses two cases, each refused with a 400.
    #
    # An agent with no per-launch model would return 200 on a session running
    # the agent's own pick, which a caller cannot tell from having got what it
    # asked for. The set is read off the registry (`Agent.per_launch_model`),
    # so a new agent inherits the guard.
    if not agents.AGENTS[agent].per_launch_model:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{agents.AGENTS[agent].label} takes no per-launch "
                f"model, so {requested_model!r} cannot be applied - "
                "launch without one and choose the model in the agent"
            ),
        )
    # For an agent that does take one, a value outside the catalog is refused:
    # the flag builder emits no --model for an unrecognised value and discards
    # the persisted model, so the session would silently run on the CLI
    # default. The catalog is exactly what the builder honours.
    if model_value not in _LAUNCH_MODEL_CATALOG[agent]:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported model for {agent}: {model_value!r}",
        )
    return model_value


def _coding_flags(
    cfg: WebappConfig, agent: str, resume: bool, model_value: str,
    effort: Optional[str] = None, context: Optional[str] = None, resume_id: str = "",
) -> List[str]:
    """The agent's CLI flags for a Coding launch, or its resume invocation.

    ``effort`` and ``context`` are a launch preset's, already checked; an empty
    ``model_value`` keeps the saved model. ``resume_id`` resumes that one
    conversation instead of rendering the picker."""
    if resume_id:
        return build_resume_flags(
            cfg, agent, model_override=model_value or None, session_id=resume_id,
            effort_override=effort, context_override=context,
        )
    if resume:
        # Swap the normal flags for the agent's resume invocation; the
        # requested `mode` decides where its picker renders — a detached
        # console (mode="remote") or a streamed PTY.
        return build_resume_flags(
            cfg, agent, model_override=model_value or None, effort_override=effort,
            context_override=context,
        )
    return _NO_MODEL_FLAG_BUILDERS[agent](
        cfg, model_override=model_value or None, effort_override=effort,
        context_override=context,
    )


@router.get("/api/apps/running")
async def get_running_apps(request: Request) -> Dict[str, Any]:
    """List apps spawned from the launcher, each bound to its port + URL.

    Records survive a webapp restart (see :mod:`src.app_runtime`), and the
    apps they name keep running through it. ``port`` is null until a descendant
    of the spawned bat binds a socket; ``url`` is null when ``port`` is
    null or no address for this PC is known (:func:`src.app_links.link_host`),
    and for a caller on another device when the app listens on loopback only
    (``this_pc_only``).
    """
    app_runtime.prune_dead()
    app_config: AppConfig = request.app.state.app_config
    host = link_host(request, app_config.tailnet_host)

    running: List[Dict[str, Any]] = []
    for inst in app_runtime.list_running():
        port = await run_on(APP_PROBES, listening_port_for_pid_tree, inst.pid)
        url, link_to, this_pc_only = None, None, False
        if port:
            addresses = await run_on(APP_PROBES, port_addresses, port)
            link_to, this_pc_only = link_host_for_listener(request, host, port, addresses)
        if link_to:
            # The app's scheme isn't known up front — probe it so the
            # phone doesn't get an https URL for a plain-HTTP Streamlit.
            scheme = await run_on(APP_PROBES, detect_local_scheme, port)
            url = app_url(link_to, scheme, port)
        running.append(
            {
                "app_id": inst.app_id,
                "name": inst.name,
                "kind": inst.kind,
                "pid": inst.pid,
                "started_at": int(inst.started_at),
                "port": port,
                "url": url,
                "this_pc_only": this_pc_only,
                "alive": True,
            }
        )
    return {"running": running}


@router.post("/api/apps/{app_id}/instances/{pid}/stop")
async def stop_app_instance(app_id: str, pid: int) -> Dict[str, Any]:
    """Kill a launcher-spawned app instance's process tree.

    Returns 404 when ``(app_id, pid)`` isn't a tracked spawn — this
    endpoint must never kill an arbitrary PID it didn't launch.
    """
    if not app_runtime.is_tracked(app_id, pid):
        raise HTTPException(
            status_code=404,
            detail=f"no tracked instance {app_id}/{pid}",
        )
    await run_on(OUTBOUND, kill_process_tree, pid)
    app_runtime.forget_spawn(app_id, pid)
    return {"stopped": pid}


# App ids with a refresh in flight: a second tap while the first is still
# stopping or starting must not stack a second relaunch.
_refreshing: set[str] = set()


def _refresh_refusal(entry: AppEntry, cfg: WebappConfig) -> Optional[str]:
    """Why this row must not be refreshed, or ``None`` when it may be.

    The launcher itself and the session-host are never refreshable: stopping
    either from a request they serve ends the request (the launcher) or every
    live Coding session (the session-host). Both are matched on what they are,
    the bat's folder and the ports their processes listen on, not on a name.
    """
    if entry.kind == KIND_CLAUDE_CODE or not entry.bat_path:
        return f"{entry.name} has nothing to refresh"
    if app_refresh.is_launcher_bat(Path(entry.bat_path)):
        return f"{entry.name} is the launcher itself and cannot refresh itself"
    tracked = [i for i in app_runtime.list_running() if i.app_id == entry.id]
    port = app_refresh.protected_port_in_use(
        tracked, (cfg.port, cfg.session_host_port)
    )
    if port is not None:
        return f"{entry.name} is serving :{port}, a launcher port, and is not refreshed"
    return None


@router.post("/api/apps/{app_id}/refresh")
async def refresh_app(app_id: str, request: Request) -> Dict[str, Any]:
    """Stop every tracked instance of an app, wait for it to exit, relaunch hidden.

    A stop that did not take is a 409 naming the pid and nothing is relaunched.
    A tray is not tracked (see ``_spawn_and_track``), so it has nothing to stop
    here and is restarted through its own ``tray.bat --restart`` instead.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    with _refuse_ambiguous_id():
        entry = get_by_id(load_registry(), app_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown app {app_id}")
    app_runtime.prune_dead()
    refusal = await run_on(APP_PROBES, _refresh_refusal, entry, cfg)
    if refusal:
        raise HTTPException(status_code=403, detail=refusal)
    if entry.id in _refreshing:
        raise HTTPException(
            status_code=409, detail=f"{entry.name} is already refreshing"
        )
    _refreshing.add(entry.id)
    try:
        return await _refresh(entry)
    finally:
        _refreshing.discard(entry.id)


async def _refresh(entry: AppEntry) -> Dict[str, Any]:
    instances = [i for i in app_runtime.list_running() if i.app_id == entry.id]
    stops = [await run_on(OUTBOUND, app_refresh.stop_instance, i) for i in instances]
    result: Dict[str, Any] = {
        "refreshed": entry.id,
        "name": entry.name,
        "kind": entry.kind,
        "stops": [{"pid": s.pid, "stopped": s.stopped} for s in stops],
    }
    stuck = [s.pid for s in stops if not s.stopped]
    if stuck:
        pids = ", ".join(str(p) for p in stuck)
        logger.warning(f"⚠️ refresh of {entry.name!r} skipped the relaunch: pid {pids} did not stop")
        raise HTTPException(
            status_code=409,
            detail=f"{entry.name}: pid {pids} did not stop, so it was not relaunched",
        )
    bat = Path(entry.bat_path)
    try:
        if entry.kind == KIND_TRAY:
            code = await run_on(OUTBOUND, restart_tray_bat, bat)
            if code != 0:
                raise HTTPException(
                    status_code=502,
                    detail=f"{entry.name}: tray.bat --restart exited {code}",
                )
            result["restart"] = {"exit_code": code}
        else:
            await run_on(OUTBOUND, _spawn_and_track, entry, True)
            result["launched"] = {"stealth": True}
    except subprocess.TimeoutExpired:
        raise HTTPException(
            status_code=504,
            detail=f"{entry.name}: tray restart not confirmed within "
            f"{TRAY_RESTART_TIMEOUT_SECONDS:.0f}s",
        )
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    logger.info(f"🔄 refreshed {entry.name!r}: stopped {len(stops)}, relaunched hidden")
    return result


# --------------------------------------------------------------- helpers

# Health for tunnel apps — probed server-side, behind a short TTL cache
# so the 4 s /api/apps poll doesn't hammer the sibling tunnels.
_HEALTH_TTL_SECONDS = 5.0
# Re-probe interval grows with consecutive failures (5s -> 30s -> 120s) so a
# down tunnel isn't re-dialled at the healthy-path cadence for as long as any
# browser tab keeps polling; resets to the base TTL on the first success.
_HEALTH_RETRY_TTLS: Tuple[float, ...] = (_HEALTH_TTL_SECONDS, 30.0, 120.0)
_health_cache: Dict[str, Tuple[float, str, int]] = {}
_health_session = requests.Session()
_health_session.verify = False
try:  # silence the self-signed-cert warning on sibling probes
    import urllib3

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:  # noqa: BLE001
    pass


def _probe_health_sync(tunnel_url: str) -> str:
    """Blocking GET ``<origin>/healthz`` → ``"up"`` | ``"down"``."""
    base = tunnel_url.split("?", 1)[0].rstrip("/")
    try:
        # security-exempt: a GET of /healthz on a tunnel URL the owner registered in the apps list; the
        # response never leaves this function, only "up" or "down" does, so it cannot be read back.
        resp = _health_session.get(f"{base}/healthz", timeout=3)
        return "up" if resp.status_code == 200 else "down"
    except requests.RequestException:
        return "down"


def _health_ttl_for(consecutive_failures: int) -> float:
    """TTL for the next re-probe, escalating with consecutive failures."""
    index = min(consecutive_failures, len(_HEALTH_RETRY_TTLS) - 1)
    return _HEALTH_RETRY_TTLS[index]


async def _health_for(urls: List[str]) -> Dict[str, str]:
    """Health per url, served from a failure-aware TTL cache; cache misses
    are probed concurrently in worker threads so the event loop never
    blocks. A failing url backs off (5s -> 30s -> 120s) instead of being
    re-probed at the healthy-path cadence; the first success resets it."""
    now = time.time()
    stale = []
    for u in urls:
        ts, _status, failures = _health_cache.get(u, (0.0, "", 0))
        if now - ts > _health_ttl_for(failures):
            stale.append(u)
    if stale:
        results = await asyncio.gather(
            *(run_on(APP_PROBES, _probe_health_sync, u) for u in stale)
        )
        for url, status in zip(stale, results):
            _, _prev_status, prev_failures = _health_cache.get(url, (0.0, "", 0))
            failures = 0 if status == "up" else prev_failures + 1
            _health_cache[url] = (now, status, failures)
    return {u: _health_cache.get(u, (0.0, "down", 0))[1] for u in urls}
