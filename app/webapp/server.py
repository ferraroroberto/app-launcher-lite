"""FastAPI webapp — phone-first launcher hub.

Routes are split across `app/webapp/routers/`, one module per family; read
the module for its surface. `docs/architecture.mmd` names every mounted router
(a test keeps that list current), so this docstring keeps no route table of its own.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, Optional, Tuple

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from starlette.responses import JSONResponse, Response
from starlette.types import Scope

from app.webapp import (
    chief_doorbell,
    loop_lag,
    package_go_live,
    perf_apply,
    supervisor,
    web_push_watch,
    worktree_sweep,
)
from app.webapp.observability import (
    RequestTimingMiddleware,
    ensure_autostart_log_handler,
    ensure_chief_events_log_handler,
    ensure_doorbell_log_handler,
    ensure_scheduler_log_handler,
    ensure_slow_log_handler,
    ensure_warning_log_handler,
    ensure_worktree_sweep_log_handler,
)
from app.webapp.restart_targets import build_restart_router, start_startup_check
from app.webapp.route_pools import (
    APP_PROBES,
    JOBS_FILES,
    MISC_FILES,
    OUTBOUND,
    SESSION_FILES,
    SESSION_HOST,
    run_on,
)
from app.webapp.routers import misc
from app.webapp.routers._helpers import PROJECT_ROOT, STATIC_DIR
from app.webapp.routers.board import board, board_owner
from app.webapp.routers.jobs import jobs
from app.webapp.routers.machine import (
    apps,
    copilot_usage,
    desktop_screen,
    diagnostics,
    package_releases,
    package_sync,
    progress,
    team_mirror,
)
from app.webapp.routers.sessions import (
    claude_code,
    conversation_link,
    session_answer,
    session_compact_quit,
    session_folder_trust,
    session_load,
    session_permission,
    session_plan_review,
    session_repo_diff,
    session_restart,
    session_screen,
    session_transcript,
    sessions,
)
from app.webapp.routers.settings import (
    auth,
    config,
    data_structure,
    documents,
    email_status,
    phone_access,
    speech,
    team_os,
    team_os_live,
    tokens,
    web_push,
    webauthn,
)
from app.webapp.static_trim import trim_js
from app.webapp.usage_mount import build_usage_router
from src import (
    app_runtime,
    instance_role,
    recordings,
    remote_access,
    request_timing,
    system_load,
)
from src.app_config import load_app_config
from src.auth.webauthn_gate import WebAuthnGate
from src.board.live import state_reconcile
from src.chief.lanes import reconcile as chief_reconcile
from src.clients import session as session_client
from src.compression import StreamSafeGZipMiddleware
from src.desktop import prevent_lock
from src.jobs.history import snapshot as jobs_snapshot
from src.jobs.run.webhook import WebhookReplayGuards
from src.launching import launcher
from src.middleware import BearerTokenMiddleware
from src.middleware.security_headers import SecurityHeadersMiddleware
from src.middleware.unreadable_config import guard_unreadable_config
from src.monitoring import stall_watch
from src.static_bundles.js_bundle import BUNDLE_DIR as JS_BUNDLE_DIR
from src.static_bundles.js_bundle import (
    BundleError,
    build_js_bundle,
    read_previous_js_bundle,
)
from src.static_versioning import (
    compute_asset_hashes,
    fleet_hash_of,
    rewrite_js_imports,
)
from src.stylesheet_bundle import BUNDLE_RELPATH, build_bundle
from src.webapp_config import load_webapp_config
from src.webapp_settings.config_file import ConfigUnreadableError

_log = logging.getLogger(__name__)
# The lifespan's instance-role lines: a child so the file handler
# takes these and not every other INFO this module logs.
_autostart_log = logging.getLogger(f"{__name__}.autostart")

_LONG_CACHE = "public, max-age=31536000, immutable"
_DAY_CACHE = "public, max-age=86400"
# Suffixes that get the year-long immutable cache. They go through the
# JS-import rewrite if .js; otherwise served as-is with the long header.
_HASHED_SUFFIXES = {".js", ".css"}
# Lightly cached (a day) — these change rarely but we don't want stale
# icons surviving for a year if we ever do swap them. .svg (the brand
# icons) is also ?v=-stamped client-side, so the day cap
# only bounds an unstamped fetch; without it Safari's heuristic cache
# held the previous icons past the deploy.
_DAY_CACHE_SUFFIXES = {".webmanifest", ".png", ".ico", ".svg"}
# Third-party bundles under static/: served as they are on disk.
_VENDOR_DIRS = ("vendor",)


# static-mount-exempt: this mount owns the JS import rewrite and per-suffix cache rules; the vendored static_mount.py is not adopted here.
class _VersionedStatic(StaticFiles):
    """Static mount that stamps Cache-Control + rewrites JS imports.

    JS files get their ``import './foo.js'`` calls rewritten to
    ``import './foo.js?v=<hash>'`` at serve time. Hashed assets get
    a year-long immutable cache; icons and manifest get a day;
    anything else falls back to defaults.
    """

    def __init__(self, *, directory: str, asset_hashes: Dict[str, str]) -> None:
        super().__init__(directory=directory)
        self._asset_hashes = asset_hashes
        self._static_dir = Path(directory)
        self._js_cache: Dict[str, Tuple[Tuple[int, int], str]] = {}

    def _served_js(self, path: Path, stat_result: os.stat_result) -> str:
        """The module as sent: comments stripped (vendored bundles are already
        minified and keep their licence text), imports stamped. Kept per file
        until it changes on disk, so a repeat request does no scan."""
        signature = (stat_result.st_mtime_ns, stat_result.st_size)
        cached = self._js_cache.get(str(path))
        if cached is not None and cached[0] == signature:
            return cached[1]
        body = path.read_text(encoding="utf-8")
        try:
            rel_parent = path.resolve().relative_to(self._static_dir.resolve()).parent
        except ValueError:
            rel_parent = Path(".")
        if rel_parent.parts[:1] != _VENDOR_DIRS:
            body = trim_js(body)
        from_dir = "" if rel_parent == Path(".") else rel_parent.as_posix()
        served = rewrite_js_imports(body, self._asset_hashes, from_dir)
        self._js_cache[str(path)] = (signature, served)
        return served

    def file_response(
        self,
        full_path: os.PathLike,
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        path = Path(full_path)
        suffix = path.suffix.lower()

        if suffix == ".js":
            try:
                body = self._served_js(path, stat_result)
            except OSError:
                return super().file_response(full_path, stat_result, scope, status_code)
            media_type, _ = mimetypes.guess_type(str(path))
            return Response(
                content=body,
                status_code=status_code,
                media_type=media_type or "text/javascript",
                headers={"Cache-Control": _LONG_CACHE},
            )

        response = super().file_response(full_path, stat_result, scope, status_code)
        if suffix in _HASHED_SUFFIXES:
            response.headers["Cache-Control"] = _LONG_CACHE
        elif suffix in _DAY_CACHE_SUFFIXES:
            response.headers["Cache-Control"] = _DAY_CACHE
        return response


def _load_stylesheet_bundle(app: FastAPI, asset_hashes: Dict[str, str]) -> Optional[str]:
    """Build the one-response stylesheet and register its route, or ``None``.

    The route is added ahead of the ``/static`` mount, which would otherwise
    answer ``/static/bundle.css`` with a 404. The bundle takes the fleet hash
    like every other asset so the index stamps its URL. On ``None`` the index
    keeps its separate links, so a failed build costs speed, not styling.
    """
    if not asset_hashes:
        return None
    try:
        bundle = build_bundle(STATIC_DIR)
    except OSError:
        _log.exception("❌ could not build the stylesheet bundle; serving separate sheets")
        return None
    if bundle is None:
        return None
    asset_hashes[BUNDLE_RELPATH] = app.state.asset_fleet_hash

    def _serve_bundle() -> Response:
        return Response(bundle, media_type="text/css", headers={"Cache-Control": _LONG_CACHE})

    app.add_api_route(f"/static/{BUNDLE_RELPATH}", _serve_bundle, include_in_schema=False)
    _log.info("ℹ️ Stylesheets bundled into /static/%s (%d bytes)", BUNDLE_RELPATH, len(bundle))
    return bundle


def _load_js_bundle(app: FastAPI, asset_hashes: Dict[str, str]) -> Optional[threading.Thread]:
    """Start bundling the ES modules in the background and register the route that serves them.

    A cold build can take minutes (esbuild is downloaded on first use), far
    past the tray's readiness deadline, so ``create_app()`` returns at once and
    ``app.state.js_bundle`` stays ``None`` until the build lands. Until then the
    index keeps loading ``main.js`` and its graph module by module, and the
    bundle route answers 404. Returns the build thread, or ``None`` when there
    is nothing to bundle.
    """
    if not asset_hashes:
        return None
    fleet = app.state.asset_fleet_hash

    app.state.js_bundle_previous = None

    def _serve_js_bundle(name: str, v: str = "") -> Response:
        bundle = getattr(app.state, "js_bundle", None)
        # A page opened on the previous build asks under that build's stamp.
        previous = app.state.js_bundle_previous
        if previous is not None and v == previous[0]:
            bundle = previous[1]
        if bundle is None or name not in bundle.files:
            return Response(status_code=404)
        body, media_type = bundle.files[name]
        return Response(body, media_type=media_type, headers={"Cache-Control": _LONG_CACHE})

    app.add_api_route(f"/static/{JS_BUNDLE_DIR}/{{name}}", _serve_js_bundle, include_in_schema=False)

    def _build() -> None:
        started = time.perf_counter()
        cache_root = PROJECT_ROOT / "webapp" / JS_BUNDLE_DIR
        try:
            # Read before the build, so an open page is served while it runs.
            app.state.js_bundle_previous = read_previous_js_bundle(STATIC_DIR, cache_root, fleet)
            bundle = build_js_bundle(STATIC_DIR, cache_root, fleet)
        except (BundleError, OSError, ValueError) as exc:
            _log.warning("⚠️ could not bundle the ES modules; serving them separately: %s", exc)
            return
        except Exception:
            _log.exception("❌ the ES-module bundle build crashed; serving the modules separately")
            return
        if bundle is None:
            return
        # The stamps go in before the bundle is published: a page rendered
        # from the bundle must find every chunk's hash.
        asset_hashes.update(
            {f"{JS_BUNDLE_DIR}/{name}": fleet for name in bundle.files if name.endswith(".js")})
        app.state.js_bundle = bundle
        size = sum(len(body) for name, (body, _) in bundle.files.items() if name.endswith(".js"))
        _log.info("ℹ️ ES modules bundled into /static/%s/ (%d files, %d bytes of JS) in %.1fs",
                  JS_BUNDLE_DIR, len(bundle.files), size, time.perf_counter() - started)

    thread = threading.Thread(target=_build, name="js-bundle-build", daemon=True)
    thread.start()
    return thread


def _load_bundles(app: FastAPI, asset_hashes: Dict[str, str]) -> None:
    """Build the stylesheet bundle now and start the ES-module bundle in the background.

    ``app.state.js_bundle`` is ``None`` until that build lands, and stays so if it fails.
    """
    app.state.stylesheet_bundle = _load_stylesheet_bundle(app, asset_hashes)
    app.state.js_bundle = None
    app.state.js_bundle_thread = _load_js_bundle(app, asset_hashes)


async def _reconcile_orphan_mirror_windows(app: FastAPI) -> None:
    """On boot, close Edge mirror windows no live session backs.

    The in-memory HWND registry (``src.launching.launcher._mirror_hwnds``) is dropped
    on every webapp restart, so mirrors opened before the restart can no
    longer be closed by sid and pile up on the desktop. Reconcile them
    against the session-host's live list — but only when that list is
    *reliable*: a failed lookup means we can't tell live from orphan, so we
    skip rather than risk closing a live session's window.

    The sweep is machine-global (``EnumWindows`` over the whole desktop), so a
    *disposable* webapp — the e2e / verify-before-ship gate's autoboot instance,
    pointed at an empty disposable session-host — would see an empty live list
    and ``WM_CLOSE`` every real ``app-launcher-lite-mirror-*`` window on the desktop,
    killing the user's live session mirrors while the sessions survive headless
    on the real ``:8466``. The disposable instance isolates the session-host but
    not this window sweep, which is machine-wide. The same holds for any other
    non-canonical instance with its own reachable, empty session-host (a
    linked worktree, or a copy forced off with the override). Only the
    canonical instance owns the desktop, so every other instance
    (``instance_role.canonical_instance``) skips the sweep entirely.
    """
    canonical, role_reason = instance_role.canonical_instance()
    if not canonical:
        # The autoboot skip is expected on every gate run, so it stays quiet.
        emit = (
            _log.debug
            if role_reason == instance_role.REASON_DISPOSABLE
            else _log.info
        )
        emit(
            "ℹ️ orphan mirror reconcile skipped — non-canonical instance "
            "(%s); the machine-global sweep must not close the canonical "
            "instance's desktop windows",
            role_reason,
        )
        return
    cfg = getattr(app.state, "webapp_config", None)
    if cfg is None:
        return
    try:
        sessions_live = await run_on(
            SESSION_HOST, session_client.list_sessions, cfg.session_host_port
        )
    except session_client.SessionHostError as exc:
        _log.debug(
            "ℹ️ orphan mirror reconcile skipped — session-host unreachable: %s",
            exc,
        )
        return
    live_sids = [
        str(s.get("session_id")) for s in sessions_live if s.get("session_id")
    ]
    try:
        closed = await run_on(
            OUTBOUND, launcher.close_orphan_mirror_windows, live_sids
        )
    except Exception as exc:  # noqa: BLE001
        _log.debug("ℹ️ orphan mirror reconcile failed: %s", exc)
        return
    if closed:
        _log.info("🧹 reconciled %d orphaned mirror window(s) on startup", closed)


# --- Jobs stranded-run reap + missed-fire coverage tick -----
# First scan is delayed so it never competes with boot; then one scan per
# interval. The whole point of this tick is that it does NOT depend on the
# Jobs tab being open — the two real missed-fire incidents (`config-map` /
# `sota-watch` registered no task at all) went unnoticed for weeks, and a
# stranded run went unreaped for over two months, precisely because
# nothing looked when nobody was looking.
_COVERAGE_FIRST_DELAY_SECONDS = 120.0


def _coverage_interval_minutes(cfg: object) -> float:
    """The configured scan interval, defensively coerced.

    A config object without the key (an older ``webapp_config.json``, or a
    stub in a test) reads as the schema default rather than raising inside
    the lifespan.
    """
    try:
        return float(getattr(cfg, "jobs_coverage_interval_minutes", 60) or 0)
    except (TypeError, ValueError):
        return 0.0


def _publish_script_missing(cfg: object) -> None:
    """Tell the chief about any job whose script moved (once per job per day)."""
    from src.chief.events import script_missing
    from src.jobs.registry.config import load_jobs

    script_missing.observe(cfg, load_jobs().jobs)


async def _coverage_cycle(cfg: object) -> None:
    """One sweep: stranded-run reap then missed-fire coverage.

    Reap runs first — :func:`src.jobs.run.reap.reap_stranded_runs_all` is
    otherwise lazy-on-read (only ``GET /api/jobs`` or the Board trigger it),
    so a stranded record from a checkout nobody polls could sit
    un-finalised, and its failure alert un-sent, indefinitely. Reaping first
    also means coverage's behavioural half sees a freshly-terminal record
    rather than a stale "running" one.

    Both halves never raise — a wedged Task Scheduler, a bad job's history,
    or an unreachable Telegram must not take the webapp's lifespan down.
    """
    from src.jobs.run.reap import reap_stranded_runs_all
    from src.jobs.schedule import coverage as jobs_coverage

    reaped = await run_on(JOBS_FILES, reap_stranded_runs_all)
    if reaped:
        _log.warning(
            "🧟 swept %d stranded run(s) across %d job(s): %s",
            sum(len(v) for v in reaped.values()),
            len(reaped),
            ", ".join(reaped),
        )
    await run_on(JOBS_FILES, _publish_script_missing, cfg)
    alerted = await run_on(OUTBOUND, jobs_coverage.check_and_alert, cfg)
    if alerted:
        _log.warning(
            "🕳️ coverage alerts pushed for %d job(s): %s",
            len(alerted),
            ", ".join(alerted),
        )


async def _sync_copilot_subagents(cfg: object) -> None:
    """Write the sub-agent model once at start, so a sub-agent added since the last save is covered."""
    try:
        await run_on(MISC_FILES, config.sync_subagent_model, cfg)
    except Exception:  # noqa: BLE001 — never take the lifespan down
        _log.exception("❌ copilot sub-agent model sync at start failed")


async def _coverage_tick(app: FastAPI) -> None:
    """Periodically reap stranded runs and scan schedule coverage.

    Started only on the **canonical** instance
    (:func:`src.instance_role.canonical_instance`): a non-canonical checkout
    carries the real config and real credentials but derives coverage (and
    reaps) from its own empty ``webapp/jobs/``, so it must never push a real
    alert to the user's phone. That covers the e2e / verify-before-ship
    autoboot webapp — the ``LAUNCHER_SESSION_HOST_PORT`` case
    and the same marker the mirror-window sweep above uses —
    *and* the git worktree that actually pushed three false alerts.
    """
    cfg = getattr(app.state, "webapp_config", None)
    if cfg is None:
        return
    interval = max(60.0, _coverage_interval_minutes(cfg) * 60.0)
    await asyncio.sleep(_COVERAGE_FIRST_DELAY_SECONDS)
    while True:
        await _coverage_cycle(cfg)
        await asyncio.sleep(interval)


# --- webapp/sessions retention sweep ------------------------
# Once a day, off the event loop. The first sweep waits well past boot so it
# never competes with the restart it follows.
_RETENTION_FIRST_DELAY_SECONDS = 600.0
_RETENTION_INTERVAL_SECONDS = 24 * 3600.0


def _session_retention_days(cfg: object) -> int:
    """The configured window in days; ``0`` (keep forever) when unset.

    Unlike the coverage interval, a config object *without* the key reads as
    off, not as the schema default: this tick deletes, so an absent setting
    must never arm it. A real :class:`~src.webapp_config.WebappConfig` always
    carries the field, but the owner's window is unknown when the file could not
    be read (the values are defaults) or its retention value is no window.
    """
    error = getattr(cfg, "load_error", "") or getattr(cfg, "retention_error", "")
    if error:
        _log.warning(
            "⚠️ session retention sweep skipped, nothing deleted: the "
            "retention window is unknown (%s)", error,
        )
        return 0
    try:
        return max(0, int(getattr(cfg, "session_retention_days", 0) or 0))
    except (TypeError, ValueError):
        return 0


async def _session_retention_tick(app: FastAPI) -> None:
    """Sweep expired ``webapp/sessions`` files once a day.

    Canonical-instance only, like the coverage tick: a disposable gate webapp
    shares this checkout's ``webapp/sessions`` but talks to its own empty
    session-host, so its "live" list would protect none of the real sessions.
    The config is re-read each cycle so a Settings save that swaps
    ``app.state.webapp_config`` is honoured without a restart.
    """
    from src import session_retention

    await asyncio.sleep(_RETENTION_FIRST_DELAY_SECONDS)
    while True:
        cfg = getattr(app.state, "webapp_config", None)
        days = _session_retention_days(cfg)
        if cfg is not None and days > 0:
            try:
                await run_on(
                    SESSION_FILES, session_retention.run_scheduled_sweep,
                    cfg.session_host_port,
                    days,
                )
            except Exception:  # noqa: BLE001 — never take the lifespan down
                _log.exception("❌ session retention sweep failed")
        await asyncio.sleep(_RETENTION_INTERVAL_SECONDS)


def _prune_recordings(app: FastAPI) -> None:
    """Drop dictation takes past Settings' keep window; a failure never blocks boot.

    An unreadable config file loads as defaults, so the owner's window is
    unknown and nothing is deleted.
    """
    cfg = getattr(app.state, "webapp_config", None)
    if cfg is None:
        return
    load_error = getattr(cfg, "load_error", "")
    if load_error:
        _log.warning(
            "⚠️ dictation recording prune skipped, nothing deleted: the keep "
            "window is unknown (%s)", load_error,
        )
        return
    try:
        recordings.prune(cfg.speech_keep_recordings_hours)
    except Exception as exc:  # noqa: BLE001 — never take the lifespan down
        _log.warning("⚠️ could not prune dictation recordings: %s", exc)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # The loop's own default executor, swapped for one that reports queue and
    # worker time to the request that submitted the work (src/request_timing.py).
    asyncio.get_running_loop().set_default_executor(request_timing.default_executor())
    config.probe_local_hub()  # so the first page read need not wait for it
    await _reconcile_orphan_mirror_windows(app)
    # Launched apps outlive a launcher restart; take the previous launcher's
    # records back now so the line naming any that died lands at boot.
    await run_on(APP_PROBES, app_runtime.adopt_previous)
    _prune_recordings(app)
    # The jobs runtime snapshot behind /api/jobs and /api/board. It
    # only walks while those polls are asking, so every instance runs it:
    # the reads it serves happen on every instance too.
    tasks = [asyncio.create_task(tick) for tick in (jobs_snapshot.tick_forever(), stall_watch.watch_forever())]
    # The header's CPU reading: one shared sampler, awake only while
    # a page polls /api/system/load.
    tasks.append(asyncio.create_task(system_load.tick_forever()))
    # The header's health light: session host, last forced restart and doorbell rings,
    # read on a one-thread pool of its own; the same route only reads the cache.
    tasks.append(asyncio.create_task(misc.launcher_health_sampler(app).tick_forever()))
    # The snapshot behind /api/version, rebuilt only while that route is polled.
    tasks.append(asyncio.create_task(misc.version_cache(app).tick_forever()))
    # The Apps tab's port listeners: scanned on a one-thread pool of its own while
    # /api/ports/probe is polled; the route only reads the snapshot.
    tasks.append(asyncio.create_task(misc.listeners_sampler(app).tick_forever()))
    # The hub's machine health beside the CPU reading: one bounded fetch per 30 s on a
    # pool of its own while /api/system/health is polled; the route only reads the cache.
    tasks.append(asyncio.create_task(misc.hub_health_sampler(app).tick_forever()))
    # Re-reads the terminal_timing_log switch each round, so a config save arms it live.
    tasks.append(asyncio.create_task(loop_lag.tick_forever(
        lambda: getattr(getattr(app.state, "webapp_config", None), "terminal_timing_log", False)
    )))
    cfg = getattr(app.state, "webapp_config", None)
    canonical, role_reason = instance_role.canonical_instance()
    if cfg is not None and canonical:
        if _coverage_interval_minutes(cfg) > 0:
            tasks.append(asyncio.create_task(_coverage_tick(app)))
        if _session_retention_days(cfg) > 0:
            tasks.append(asyncio.create_task(_session_retention_tick(app)))
        # Always started: it re-reads the chief_doorbell toggle every tick and
        # does nothing while it is off, so a Settings save arms it live.
        tasks.append(asyncio.create_task(chief_doorbell.tick_forever(app)))
        # Board answers a restart left waiting run once, at start. Canonical
        # instance only, so a disposable gate webapp never posts to GitLab.
        tasks.append(asyncio.create_task(board_owner.resume_answer_jobs(app)))
        # Always started: it reads the Prevent lock switch every beat and holds
        # and sends nothing while it is off. Canonical instance only, so a
        # disposable gate webapp never moves the real pointer.
        tasks.append(asyncio.create_task(prevent_lock.tick_forever(app)))
        # A managed lane whose hook missed its turn end or exit still reaches
        # the mailbox. Canonical only: it writes the real chief inbox.
        tasks.append(asyncio.create_task(chief_reconcile.tick_forever(
            lambda: getattr(app.state, "webapp_config", None)
        )))
        # Hook-state rows whose process is gone become history. Canonical only:
        # it rewrites the real state file against the real session-host.
        tasks.append(asyncio.create_task(state_reconcile.tick_forever(
            lambda: getattr(app.state, "webapp_config", None)
        )))
        tasks.append(asyncio.create_task(worktree_sweep.tick_forever(app)))
        # Canonical only: it rewrites the real Copilot settings file. A few file reads, awaited.
        await _sync_copilot_subagents(cfg)
        # Each moving part of a session is probed; a flagged one shows on the
        # Board and lands in the chief's mailbox. It never restarts the session
        # host. Canonical only: it writes the real chief inbox.
        tasks.append(asyncio.create_task(supervisor.tick_forever(app)))
        # The Projects tiles' ahead/behind fetch round, the Board events for subscribed
        # phones (web push) and merged runtime package bumps going live. Canonical only, so a
        # gate or worktree webapp stays offline and never moves or restarts a real checkout.
        tasks.extend(asyncio.create_task(loop) for loop in (claude_code.fetch_tick_forever(app), web_push_watch.tick_forever(app), team_os_live.tick_forever(app), package_go_live.tick_forever(app)))
        # One update check per process start (never on a timer); with the
        # Update automatically setting on it also pulls a checkout that is only
        # behind. It never restarts anything.
        start_startup_check(app)
    elif not canonical:
        # The autoboot case is expected on every gate run, so it stays quiet;
        # any *other* non-canonical instance is a surprise worth finding in
        # the log after the phone buzzes.
        emit, mark = (
            (_autostart_log.debug, "ℹ️")
            if role_reason == instance_role.REASON_DISPOSABLE
            else (_autostart_log.warning, "⚠️")
        )
        emit(
            "%s jobs coverage + session retention ticks and the chief doorbell "
            "skipped — non-canonical instance (%s, root=%s); only the canonical "
            "checkout may alert, reap or ring",
            mark,
            role_reason,
            instance_role.PROJECT_ROOT,
        )
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


def _budget_overrides(app: FastAPI):
    """The config's ``request_budgets`` times ``request_budget_scale``, read per request so a save applies live."""

    def read():
        cfg = getattr(app.state, "webapp_config", None)
        if cfg is None:
            return None
        return request_timing.scaled_overrides(cfg.request_budgets, cfg.request_budget_scale)

    return read


def _config_unreadable(_request: Request, exc: Exception) -> JSONResponse:
    """A refused settings save, for the routes that do not catch it themselves."""
    return JSONResponse({"detail": str(exc)}, status_code=409)


def _mount_routers(app: FastAPI) -> None:
    app.include_router(misc.router)
    app.include_router(auth.router)
    # Settings > Security: the Password row's route.
    app.include_router(auth.build_security_router(app))
    app.include_router(config.router)
    app.include_router(copilot_usage.router)
    app.include_router(documents.router)
    app.include_router(data_structure.router)
    app.include_router(diagnostics.router)
    app.include_router(tokens.router)
    app.include_router(apps.router)
    app.include_router(jobs.router)
    app.include_router(sessions.router)
    app.include_router(claude_code.router)
    app.include_router(session_transcript.router)
    app.include_router(conversation_link.router)
    app.include_router(session_repo_diff.router)
    app.include_router(session_screen.router)
    app.include_router(session_load.router)
    app.include_router(session_answer.router)
    app.include_router(session_folder_trust.router)
    app.include_router(session_permission.router)
    app.include_router(session_compact_quit.router)
    app.include_router(session_plan_review.router)
    app.include_router(session_restart.router)
    app.include_router(desktop_screen.router)
    app.include_router(board.router)
    app.include_router(progress.router)
    app.include_router(team_mirror.router)
    app.include_router(package_sync.router)
    app.include_router(package_releases.router)
    app.include_router(team_os.router)
    app.include_router(team_os_live.router)
    app.include_router(speech.router)
    app.include_router(email_status.router)
    app.include_router(phone_access.router)
    app.include_router(webauthn.router)
    app.include_router(web_push.router)
    app.include_router(build_restart_router(app))
    # Local-only view/tap log. Behind the bearer-token middleware like
    # every /api route; static/shell/usage.js hands the vendored client the bearer
    # header through its `headers` option.
    app.include_router(build_usage_router())


def create_app() -> FastAPI:
    app_config = load_app_config()
    webapp_cfg = load_webapp_config()

    auth.ensure_log_handler()
    ensure_slow_log_handler()
    ensure_autostart_log_handler(_autostart_log)
    ensure_doorbell_log_handler(chief_doorbell.logger)
    ensure_worktree_sweep_log_handler(logging.getLogger("src.worktrees.service"), worktree_sweep.logger)
    ensure_chief_events_log_handler()
    ensure_scheduler_log_handler()
    ensure_warning_log_handler()

    app = FastAPI(
        title="Launcher", version="0.1.0", lifespan=_lifespan,
        exception_handlers={ConfigUnreadableError: _config_unreadable},
    )

    app.add_middleware(
        BearerTokenMiddleware,
        get_config=lambda: app.state.webapp_config,
    )
    guard_unreadable_config(app, webapp_cfg, _log)
    # Outside the auth middleware, so the timing covers it.
    app.add_middleware(RequestTimingMiddleware, get_budget_overrides=_budget_overrides(app))
    # Outside auth too, so a refusal carries the headers as well.
    app.add_middleware(SecurityHeadersMiddleware)
    # Added last → outermost, so an auth failure or a bodyless 304 passes
    # through it unchanged. No bypass path: the SSE stream is
    # `text/event-stream`, skipped by content type.
    app.add_middleware(StreamSafeGZipMiddleware, bypass_paths=())

    app.state.app_config = app_config
    app.state.webapp_config = webapp_cfg
    # The thread pools are built at import; size them to the saved limits now,
    # and again on every Settings > Performance save.
    perf_apply.apply(webapp_cfg)
    app.state.webauthn_gate = WebAuthnGate()
    app.state.webhook_replay = WebhookReplayGuards()
    app.state.login_lockout = auth.build_login_lockout(lambda: app.state.webapp_config)
    # The PC load sheet's IP row, and the hostname verdicts app links read. A
    # daemon thread, so the lookups neither block nor fail startup.
    threading.Thread(
        target=remote_access.refresh,
        args=(app_config.tailnet_host, webapp_cfg.webauthn_rp_id),
        name="remote-access-discovery", daemon=True,
    ).start()

    asset_hashes = compute_asset_hashes(STATIC_DIR)
    app.state.asset_hashes = asset_hashes
    app.state.asset_fleet_hash = fleet_hash_of(asset_hashes)
    if asset_hashes:
        _log.info("ℹ️ Static assets stamped at fleet hash %s (%d files)", app.state.asset_fleet_hash, len(asset_hashes))

    _load_bundles(app, asset_hashes)

    if STATIC_DIR.exists():
        app.mount(
            "/static",
            _VersionedStatic(directory=str(STATIC_DIR), asset_hashes=asset_hashes),
            name="static",
        )

    _mount_routers(app)

    return app


# Module-level app for `uvicorn app.webapp.server:app`.
app = create_app()
