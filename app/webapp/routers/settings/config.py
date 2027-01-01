"""Launcher config read/patch + machine status readout.

`/api/status` exposes the tunnel URL, TLS cert presence, and a
terminal-reachability hint so the SPA can explain up front when the
live terminal won't work on the current connection.
"""

from __future__ import annotations

import logging
from concurrent.futures import Future
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.webapp import perf_apply
from app.webapp.chief_explainer import explainer_payload
from app.webapp.route_pools import MISC_FILES, OUTBOUND, run_on
from app.webapp.routers._helpers import (
    PROJECT_ROOT,
    cert_present,
    maybe_json,
)
from app.webapp.serve_modes import HTTP_BOUND, http_bind_state
from src import boot_autostart, password, private_network
from src.agents import AGENTS, DEFAULT_AGENT
from src.app_config import AppConfig
from src.auth import tls_certificate
from src.chief.autopilot import autopilot_mode, checked_mode
from src.chief.lanes import skills_preflight
from src.chief.lanes import timings as chief_timings
from src.chief.lanes import triggers as chief_triggers
from src.chief.lanes.launch_settings import chief_model_problem
from src.clients import gitlab_check, hub_endpoint, hub_health
from src.desktop import lid_keep_awake, prevent_lock
from src.launching import copilot_remote, copilot_subagents
from src.launching.flags import build_copilot_flags, missing_default_copilot_models
from src.launching.presets import (
    PRESET_CONTEXTS,
    PresetError,
    checked_launch_presets,
    efforts_for,
)
from src.middleware import (
    owner_setting_gate,
    private_network_switch_gate,
    terminal_reachability,
)
from src.safe_files.safe_redact import redact
from src.session_view.files import outbox as session_outbox
from src.team_os.root import RootRefusal, checked_team_os_root
from src.team_os.sources import (
    MAX_SOURCES,
    SourceError,
    checked_skill_sources,
    resolve_sources,
)
from src.webapp_config import (
    COPILOT_SUBAGENT_INHERIT,
    MAX_CHIEF_AUTO_COMPACT_THRESHOLD,
    MAX_CHIEF_FALLBACK_MINUTES,
    MAX_CHIEF_WORKER_CAP,
    MAX_COPILOT_MONTHLY_CREDITS,
    MAX_LARGE_UPLOAD_MAX_MB,
    MAX_SPEECH_KEEP_RECORDINGS_HOURS,
    MAX_TERMINAL_HISTORY_LINES,
    MIN_CHIEF_AUTO_COMPACT_THRESHOLD,
    MIN_CHIEF_WORKER_CAP,
    MIN_COPILOT_MONTHLY_CREDITS,
    MIN_LARGE_UPLOAD_MAX_MB,
    MIN_TERMINAL_HISTORY_LINES,
    VALID_COPILOT_CONTEXTS,
    VALID_COPILOT_EFFORTS,
    VALID_SERVE_OVER,
    WebappConfig,
    board_dispatch_problem,
    update_webapp_config,
)
from src.webapp_settings import performance

logger = logging.getLogger(__name__)

router = APIRouter()

CERT_DIR = PROJECT_ROOT / "webapp" / "certificates"


def _serving_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """Settings > Connections > Serve over: the saved choice and the pair on disk.

    The page's own scheme is the browser's to read; what is saved applies at
    the next restart.
    """
    cert = tls_certificate.certificate_status(CERT_DIR)
    bind_state, bind_port = http_bind_state()
    return {
        "mode": cfg.serve_over,
        "modes": list(VALID_SERVE_OVER),
        "http_port": cfg.serve_http_port,
        # Whether this process's start bound the second port: true, false
        # (another process holds it) or null (not a Both start).
        "http_bind": {"bound": None if bind_state is None else bind_state == HTTP_BOUND, "port": bind_port},
        "cert": {"present": cert.present, "self_signed": cert.self_signed, "expires": cert.expires},
    }


def _chief_config_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """Settings > Chief's values, each number with its range."""
    return {
        # The chief's auto-compact threshold: percent, 0 = off.
        "chief_auto_compact_threshold": cfg.chief_auto_compact_threshold,
        "chief_auto_compact_threshold_min": MIN_CHIEF_AUTO_COMPACT_THRESHOLD,
        "chief_auto_compact_threshold_max": MAX_CHIEF_AUTO_COMPACT_THRESHOLD,
        "chief_doorbell": cfg.chief_doorbell,
        # The launcher's fallback wake for the chief: minutes, 0 = off.
        "chief_fallback_minutes": cfg.chief_fallback_minutes,
        "chief_fallback_minutes_max": MAX_CHIEF_FALLBACK_MINUTES,
        # The chief's tunable timings with their ranges, and the fixed ones
        # the read-only "How the chief works" panel lists.
        **chief_timings.config_payload(cfg),
        "chief_fixed_timings": chief_timings.fixed_payload(),
        # The same panel's loop, live values and asks and never lists.
        "chief_explainer": explainer_payload(cfg),
        "chief_auto_drain": cfg.chief_auto_drain,
        "chief_ask_when_lane_free": cfg.chief_ask_when_lane_free,
        # The chief tick's close-out pass: off (default), dry-run or on.
        "chief_autopilot": autopilot_mode(cfg),
        "chief_job_failures": cfg.chief_job_failures,
        "package_go_live": cfg.package_go_live,
        # The queue triggers, all off by default; schedules as the lines typed.
        **chief_triggers.config_payload(cfg),
        # The chief's model, context, effort and worker cap, read-only here so
        # the Settings > Chief row can show them without a passkey prompt.
        # Writes stay on the passkey-gated PUT /api/board/chief/settings.
        "chief_model": cfg.chief_model,
        "chief_model_problem": chief_model_problem(cfg),
        "chief_context": cfg.chief_context,
        "chief_effort": cfg.chief_effort,
        "chief_worker_cap": cfg.chief_worker_cap,
        "chief_worker_cap_scope": cfg.chief_worker_cap_scope,
        "chief_worker_cap_min": MIN_CHIEF_WORKER_CAP,
        "chief_worker_cap_max": MAX_CHIEF_WORKER_CAP,
    }


_hub_probe: Optional[Future] = None


def probe_local_hub() -> None:
    """Start looking for the hub on this PC, unless a look is already running:
    at app start, and again when the last answer is old."""
    global _hub_probe
    if _hub_probe is None or _hub_probe.done():
        _hub_probe = OUTBOUND.submit(hub_endpoint.DETECTOR.detect)


def _hub_readout(cfg: WebappConfig) -> Tuple[Dict[str, Any], hub_endpoint.HubEndpoint]:
    """Settings > Local hub's keys, and where audio goes. Never waits for a
    probe: a stale result is served while a fresh one runs."""
    found, fresh = hub_endpoint.DETECTOR.cached()
    if not fresh:
        probe_local_hub()
    local = found or hub_endpoint.PENDING
    keys = {
        # The saved address (empty = look it up), the one in use with where it
        # came from, and the one detected on this PC, which the "Use the local
        # hub" button saves.
        "llm_hub_url": cfg.llm_hub_url,
        "llm_hub": asdict(hub_endpoint.resolve(cfg.llm_hub_url, detector_fn=lambda: local)),
        "llm_hub_local": asdict(local),
        # True until the first look ends: the page asks once more shortly.
        "llm_hub_pending": found is None,
    }
    return keys, hub_endpoint.speech(cfg.speech_base_url, cfg.llm_hub_url, detector_fn=lambda: local)


@router.get("/api/config")
async def get_config(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    hub_keys, speech_to = _hub_readout(cfg)
    return {
        "host": cfg.host,
        "port": cfg.port,
        "projects_dir": cfg.projects_dir,
        "projects_ignore": cfg.projects_ignore,
        # Folders, besides a session's own, an agent may send Chat files from:
        # the text as typed, so Settings shows what the owner wrote.
        "outbox_scratch_roots": cfg.outbox_scratch_roots,
        # Settings > Folders: open any local file, secrets aside.
        "outbox_allow_any_local_path": cfg.outbox_allow_any_local_path,
        # Coding-row buttons the user hid; the SPA filters the row strip on this.
        "coding_hidden_agents": cfg.coding_hidden_agents,
        "coding_favorite_agent": cfg.coding_favorite_agent,
        # The named model + effort presets the dropdowns offer.
        "launch_presets": cfg.launch_presets,
        # Where the SPA opens a session: the PC window, and Chat first.
        "open_sessions_in_window": cfg.open_sessions_in_window,
        "open_sessions_in_chat": cfg.open_sessions_in_chat,
        # Settings > Sessions > Window browser: where the PC window opens.
        "mirror_browser": cfg.mirror_browser,
        "photo_compression": cfg.photo_compression,
        # Settings > This PC > Prevent lock: the stored switch (off by default).
        "prevent_lock": cfg.prevent_lock,
        # Settings › Terminal: trust the private network for the terminal-grade
        # routes, and (a second switch) for the screen view too.
        "terminal_allow_private_lan": cfg.terminal_allow_private_lan,
        "screen_allow_private_lan": cfg.screen_allow_private_lan,
        "apps_scan_root": cfg.apps_scan_root,
        "team_os_dir": cfg.team_os_dir,
        # Settings > Skill sources and the Team OS tab's session match: the
        # effective sources (the one made from team_os_dir when none is saved),
        # whether any is saved, and how many the list may hold.
        "skill_sources": [source.as_dict() for source in resolve_sources(cfg)],
        "skill_sources_saved": bool(cfg.skill_sources),
        "skill_sources_max": MAX_SOURCES,
        "fleet_config_dir": cfg.fleet_config_dir,
        "skills_dir": cfg.skills_dir,
        # Settings > Chief shows where each issue skill resolves and whether it is found.
        "skills_preflight": skills_preflight.payload(cfg.skills_dir, cfg.fleet_config_dir),
        # The forge the Board reads: a GitLab group and, for a self-hosted
        # instance, its host.
        "gitlab_group": cfg.gitlab_group,
        "gitlab_host": cfg.gitlab_host,
        "gitlab_token_location": cfg.gitlab_token_location,
        # Settings > Folders: where the Team Mirror privacy scan reads its term list.
        "mirror_term_list_path": cfg.mirror_term_list_path,
        # Settings > Local hub.
        **hub_keys,
        # Speech to text. The key is write-only: only whether one is set goes out.
        "speech": {
            "enabled": cfg.speech_enabled,
            "base_url": cfg.speech_base_url,
            # Where audio goes now: the base URL, else the hub's /v1.
            "endpoint": asdict(speech_to),
            "model": cfg.speech_model,
            "api_key_set": bool(cfg.speech_api_key),
            "keep_recordings_hours": cfg.speech_keep_recordings_hours,
            "keep_recordings_hours_max": MAX_SPEECH_KEEP_RECORDINGS_HOURS,
        },
        "email": {"enabled": cfg.email_enabled},  # the switch; its live state is /api/email/status
        "serving": _serving_payload(cfg),
        # Settings > Performance: each speed limit with its range, the two
        # presets and which one the stored values equal.
        "performance": performance.payload(cfg),
        "terminal_history_lines": cfg.terminal_history_lines,
        "terminal_history_lines_min": MIN_TERMINAL_HISTORY_LINES,
        "terminal_history_lines_max": MAX_TERMINAL_HISTORY_LINES,
        # The compose bar's large-file attach limit, in MB.
        "large_upload_max_mb": cfg.large_upload_max_mb,
        "large_upload_max_mb_min": MIN_LARGE_UPLOAD_MAX_MB,
        "large_upload_max_mb_max": MAX_LARGE_UPLOAD_MAX_MB,
        **_chief_config_payload(cfg),
        "copilot": copilot_payload(cfg),
        "board_dispatch_model": cfg.board_dispatch_model,
        "auth_password_set": password.is_configured(legacy=cfg.auth_password),
        # Boot-autostart toggle: live-queried, not stored in
        # webapp_config.json — the Startup-folder wrapper bat's presence
        # *is* the state, so a stale cached bool can never drift from it.
        "boot_autostart_enabled": boot_autostart.is_enabled(),
    }


def copilot_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """The Copilot launch settings, the choices Settings offers and the flags they build."""
    return {
        "skip_permissions": cfg.copilot_skip_permissions,
        "models_available": list(cfg.copilot_models),
        "models_missing_defaults": missing_default_copilot_models(cfg),
        "model": cfg.copilot_model,
        # The one sub-agent model ("" = Copilot's defaults) and what the last
        # write into Copilot's settings did, failures included.
        "subagent_model": cfg.copilot_subagent_model,
        "subagent_sync": copilot_subagents.last_payload(),
        "autopilot": cfg.copilot_autopilot,
        "remote_session": cfg.copilot_remote_session,
        "remote_cli_state": copilot_remote.read_state(),
        "context": cfg.copilot_context,
        "contexts_available": list(VALID_COPILOT_CONTEXTS),
        # What a launch preset may pick: each listed model's efforts (the catalog
        # narrows one, any other model takes every level) and the context tiers.
        "preset_efforts": {
            model: list(efforts_for("copilot", model)) for model in cfg.copilot_models
        },
        "preset_contexts": list(PRESET_CONTEXTS),
        "effort": cfg.copilot_effort,
        "efforts_available": list(VALID_COPILOT_EFFORTS),
        "computed_flags": build_copilot_flags(cfg),
        # The Usage card's monthly allowance, in AI credits.
        "monthly_credits": cfg.copilot_monthly_credits,
        "monthly_credits_min": MIN_COPILOT_MONTHLY_CREDITS,
        "monthly_credits_max": MAX_COPILOT_MONTHLY_CREDITS,
    }


def _checked_outbox_roots(raw: Any, current: List[str]) -> List[str]:
    """The trimmed send-folder list, or a 400 naming the first entry that
    cannot be one. A stored entry (in ``current``) is forgiven a folder that
    has since gone, so that cannot block removing a different one; only a new
    entry must exist."""
    if not isinstance(raw, list) or not all(isinstance(p, str) for p in raw):
        raise HTTPException(status_code=400, detail="outbox_scratch_roots must be a list of folders")
    entries = [p.strip() for p in raw if p.strip()]
    if not entries:
        raise HTTPException(
            status_code=400,
            detail="Keep at least one folder: an empty list would bring the default back.",
        )
    for index, entry in enumerate(entries):
        try:
            session_outbox.check_root(
                entry, entries[:index], forgive_missing=entry in current
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    return entries


def _checked_model_list(raw: Any) -> List[str]:
    """The Copilot model list: trimmed, de-duplicated, at least one id."""
    if not isinstance(raw, list) or not all(isinstance(m, str) for m in raw):
        raise HTTPException(status_code=400, detail="copilot_models must be a list of model ids")
    models = list(dict.fromkeys(m.strip() for m in raw if m.strip()))
    if not models:
        raise HTTPException(status_code=400, detail="copilot_models needs at least one model id")
    return models



def _checked_subagent_model(patch: Dict[str, Any], cfg: WebappConfig) -> None:
    """A 400 for a sub-agent model the (patched) model list does not offer."""
    model = patch.get("copilot_subagent_model")
    if model and model != COPILOT_SUBAGENT_INHERIT and model not in patch.get("copilot_models", cfg.copilot_models):
        raise HTTPException(status_code=400, detail=f"copilot_subagent_model {model!r} is not in copilot_models")


def _checked_board_dispatch_model(patch: Dict[str, Any], cfg: WebappConfig) -> None:
    """A 400 for a Board "Start with" pick the (patched) model list does not offer.

    Refused here, not only in ``_validate``: that also runs on load, where a pick
    an edited model list dropped falls back to Default instead."""
    if "board_dispatch_model" not in patch:
        return
    problem = board_dispatch_problem(
        patch["board_dispatch_model"], patch.get("copilot_models", cfg.copilot_models)
    )
    if problem:
        raise HTTPException(status_code=400, detail=problem)

# The two switches that widen who reaches the terminal-grade routes; changing
# either is gated on the caller (private_network_switch_gate).
PRIVATE_NETWORK_KEYS = ("terminal_allow_private_lan", "screen_allow_private_lan")


# The Settings switches: a truthy string must never flip
# one ("false" is truthy in Python), so patch_config refuses anything but a bool.
_SWITCH_KEYS = (
    "open_sessions_in_window",
    "open_sessions_in_chat",
    "chief_doorbell",
    "chief_auto_drain",
    "chief_ask_when_lane_free",
    "chief_job_failures",
    "package_go_live",
    "chief_trigger_label",
    "chief_trigger_ci",
    "chief_trigger_schedule",
    "copilot_skip_permissions",
    "copilot_autopilot",
    "copilot_remote_session",
    "speech_enabled",
    "email_enabled",
    "prevent_lock",
    "outbox_allow_any_local_path",
    *PRIVATE_NETWORK_KEYS,
)


# The settings POST /api/config may change; any other body key is ignored.
# Settings > Folders > Package releases: the checkout and two git remotes of the second git host.
_RELEASE_KEYS = ("release_checkout", "release_source_remote", "release_second_remote")
_PATCH_KEYS = frozenset({
    "projects_dir",
    "projects_ignore",
    "outbox_scratch_roots",
    "outbox_allow_any_local_path",
    "coding_hidden_agents",
    "coding_favorite_agent",
    "launch_presets",
    "open_sessions_in_window",
    "open_sessions_in_chat",
    "mirror_browser",
    "photo_compression",
    "prevent_lock",
    *PRIVATE_NETWORK_KEYS,
    "apps_scan_root",
    "skill_sources",
    "fleet_config_dir",
    "skills_dir",
    "gitlab_group",
    "gitlab_host",
    "gitlab_token_location",
    "mirror_term_list_path",
    *_RELEASE_KEYS,
    "llm_hub_url",
    "speech_enabled",
    "email_enabled",
    "speech_base_url",
    "speech_model",
    "speech_api_key",
    "speech_keep_recordings_hours",
    "serve_over",
    "serve_http_port",
    "terminal_history_lines",
    "large_upload_max_mb",
    "chief_auto_compact_threshold",
    "chief_fallback_minutes",
    *chief_timings.TUNABLE_KEYS,
    "chief_doorbell",
    "chief_auto_drain",
    "chief_ask_when_lane_free",
    "chief_autopilot",
    "chief_job_failures",
    "package_go_live",
    "chief_trigger_label",
    "chief_trigger_label_name",
    "chief_trigger_ci",
    "chief_trigger_schedule",
    "chief_trigger_schedules",
    "copilot_skip_permissions",
    "copilot_models",
    "copilot_model",
    "copilot_subagent_model",
    "board_dispatch_model",
    "copilot_autopilot",
    "copilot_remote_session",
    "copilot_context",
    "copilot_effort",
    "copilot_monthly_credits",
    *performance.KEYS,
})


def _checked_whole_number(patch: Dict[str, Any], key: str, what: str) -> None:
    """Refuse a bool or a float for a whole-number setting (a bool is an int in
    Python and a float would be silently truncated); the range is _validate's."""
    if key in patch:
        value = patch[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise HTTPException(status_code=400, detail=f"{key} must be {what}")


def _settle_private_network(patch: Dict[str, Any], cfg: WebappConfig) -> None:
    """Keep the screen switch under the terminal one: turning the terminal
    switch off turns the screen off with it, and the screen switch cannot be
    turned on while the terminal one is off (a 400)."""
    terminal_on = patch.get("terminal_allow_private_lan", cfg.terminal_allow_private_lan)
    if not terminal_on:
        if patch.get("screen_allow_private_lan"):
            raise HTTPException(
                status_code=400,
                detail="screen_allow_private_lan needs terminal_allow_private_lan on first",
            )
        patch["screen_allow_private_lan"] = False
    logger.info(
        "ℹ️  private-network switches: terminal=%s screen=%s",
        terminal_on, patch.get("screen_allow_private_lan", cfg.screen_allow_private_lan),
    )


async def _checked_hub_url(raw: Any) -> str:
    """The hub URL to save: its shape checked, and (unless clearing it) the hub
    shown to answer ``/healthz`` now. A refusal is a 400 carrying the reason and
    nothing is saved."""
    try:
        url = hub_health.checked_url(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if url:
        try:
            await run_on(OUTBOUND, hub_health.check_answers, url)
        except hub_health.HubHealthError as exc:
            logger.info("⚠️  hub URL refused: %s", exc)
            raise HTTPException(status_code=400, detail=str(exc)) from None
    return url


def _note_hub_url_change(app: Any, old: str, new: str) -> None:
    """The sampler reads the URL per fetch; dropping its snapshot keeps the old
    hub's verdict from showing under the new address."""
    if new == old:
        return
    sampler = getattr(app.state, "hub_health_sampler", None)
    if sampler is not None:
        sampler.reset()
    logger.info("ℹ️  hub URL %s", "set" if new else "cleared")


@router.post("/api/gitlab/test")
async def gitlab_test(request: Request) -> Dict[str, str]:
    """Test the saved GitLab sign-in with two read-only calls: ``{"state", "detail",
    "source", "user"}``. Reads only the saved settings, never a host from the
    request, so a token cannot be pointed at another server."""
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(OUTBOUND, gitlab_check.check_connection, cfg.gitlab_group, cfg.gitlab_host)


def _checked_autopilot_input(patch: Dict[str, Any]) -> None:
    """Answer a 400 for an autopilot mode that is not one of the three: an unknown one is never stored."""
    if "chief_autopilot" in patch:
        try:
            patch["chief_autopilot"] = checked_mode(patch["chief_autopilot"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


def _checked_trigger_inputs(patch: Dict[str, Any]) -> None:
    """Normalise the queue triggers' label name and schedule lines, or answer a 400 that names the
    line the chief's drain could not act on."""
    if "chief_trigger_label_name" in patch:
        patch["chief_trigger_label_name"] = str(patch["chief_trigger_label_name"] or "").strip()
    if "chief_trigger_schedules" in patch:
        try:
            patch["chief_trigger_schedules"] = chief_triggers.checked_schedules(patch["chief_trigger_schedules"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


def _refused_list(patch: Dict[str, Any], key: str, check: Any, error: type) -> Optional[JSONResponse]:
    """Replace ``patch[key]`` with its checked list, or answer a 400 for the refusal.

    The field and row ride along so Settings can show the message beside the
    control it is about.
    """
    try:
        patch[key] = check(patch[key])
    except error as exc:
        return JSONResponse(
            status_code=400, content={"detail": str(exc), "field": exc.field, "index": exc.index},
        )
    return None


def _patch_from(body: Dict[str, Any]) -> Dict[str, Any]:
    """The settings in ``body`` that POST /api/config may change; any other key is ignored.

    The Team OS root is refused, not ignored: a save that quietly dropped the
    redirect would read as done.
    """
    if "team_os_dir" in body:
        raise HTTPException(
            status_code=400,
            detail="team_os_dir is set through POST /api/settings/team-os-root, not here",
        )
    return {k: v for k, v in body.items() if k in _PATCH_KEYS}


@router.post("/api/config", response_model=None)
async def patch_config(request: Request) -> Any:
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    patch = _patch_from(body)
    # projects_ignore is a list of patterns — coerce to a clean string
    # list so a stray scalar from the client can't corrupt the config.
    if "projects_ignore" in patch:
        raw = patch["projects_ignore"]
        patch["projects_ignore"] = [
            str(p).strip() for p in (raw or []) if str(p).strip()
        ]
    # The Chat send folders are checked on write, here, and not in
    # `_validate`: that also runs on load, where a folder deleted since it was
    # saved must not take the whole file down.
    if "outbox_scratch_roots" in patch:
        patch["outbox_scratch_roots"] = _checked_outbox_roots(
            patch["outbox_scratch_roots"], cfg.outbox_scratch_roots
        )
    if "coding_hidden_agents" in patch:
        patch["coding_hidden_agents"] = [
            str(p).strip() for p in (patch["coding_hidden_agents"] or []) if str(p).strip()
        ]
    for key, check, error in (
        ("launch_presets", checked_launch_presets, PresetError),
        ("skill_sources", checked_skill_sources, SourceError),
    ):
        refusal = _refused_list(patch, key, check, error) if key in patch else None
        if refusal is not None:
            return refusal
    if "copilot_models" in patch:
        patch["copilot_models"] = _checked_model_list(patch["copilot_models"])
    _checked_board_dispatch_model(patch, cfg)
    for key in (
        "skills_dir", "gitlab_group", "gitlab_host", "copilot_model", "copilot_subagent_model",
        "copilot_context", "copilot_effort", "speech_base_url", "speech_model", "speech_api_key", "serve_over",
    ):
        if key in patch:
            patch[key] = str(patch[key] or "").strip()
    _checked_subagent_model(patch, cfg)
    for key in ("release_source_remote", "release_second_remote"):
        if key in patch:
            patch[key] = str(patch[key] or "").strip()
    for key in ("mirror_term_list_path", "gitlab_token_location", "release_checkout"):
        # Explorer's "Copy as path" wraps the path in quotes. A path with nothing
        # behind it is saved as typed: its reader then names the problem.
        if key in patch:
            patch[key] = str(patch[key] or "").strip().strip('"').strip()
    if "llm_hub_url" in patch:
        patch["llm_hub_url"] = await _checked_hub_url(patch["llm_hub_url"])
    _checked_whole_number(patch, "chief_auto_compact_threshold", "an integer percent")
    _checked_whole_number(patch, "chief_fallback_minutes", "a whole number of minutes")
    for spec in chief_timings.TUNABLES:
        _checked_whole_number(patch, spec.key, f"a whole number of {spec.unit}")
    _checked_whole_number(patch, "large_upload_max_mb", "a whole number of MB")
    _checked_whole_number(patch, "speech_keep_recordings_hours", "a whole number of hours")
    _checked_whole_number(patch, "copilot_monthly_credits", "a whole number of AI credits")
    _checked_whole_number(patch, "serve_http_port", "a whole port number")
    _checked_trigger_inputs(patch)
    _checked_autopilot_input(patch)
    for key in performance.KEYS:
        problem = performance.type_problem(key, patch[key]) if key in patch else None
        if problem:
            raise HTTPException(status_code=400, detail=problem)
    for key in _SWITCH_KEYS:
        if key in patch and not isinstance(patch[key], bool):
            raise HTTPException(
                status_code=400, detail=f"{key} must be true or false"
            )
    # Publish runs the release checkout's own script, so naming it is the owner's to do.
    if any(key in patch for key in _RELEASE_KEYS):
        refusal = owner_setting_gate(request, "the release settings")
        if refusal is not None:
            return refusal
    if any(key in patch for key in PRIVATE_NETWORK_KEYS):
        refusal = private_network_switch_gate(request)
        if refusal is not None:
            return refusal
        _settle_private_network(patch, cfg)
    # The favourite agent must name a registered agent; an unknown id is
    # coerced to DEFAULT_AGENT rather than stored, because the row renders
    # exactly one launch button and a dangling id would leave it with none.
    if "coding_favorite_agent" in patch:
        wanted = str(patch["coding_favorite_agent"] or "").strip()
        patch["coding_favorite_agent"] = (
            wanted if wanted in AGENTS else DEFAULT_AGENT
        )
    try:
        new_cfg = update_webapp_config(**patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    request.app.state.webapp_config = new_cfg
    await _apply_saved(request.app, patch, cfg, new_cfg)
    return {"ok": True, "copilot": copilot_payload(new_cfg)}


async def _apply_saved(app: Any, patch: Dict[str, Any], old: WebappConfig, new: WebappConfig) -> None:
    """What a saved setting changes outside the config file."""
    _note_hub_url_change(app, old.llm_hub_url, new.llm_hub_url)
    if "prevent_lock" in patch:
        # The loop applies the switch at once, so off releases the keep-awake request now.
        prevent_lock.poke()
    if any(key in patch for key in performance.KEYS):
        perf_apply.apply(new)
    # A model-list edit that drops the sub-agent model clears it, which is written too.
    if "copilot_subagent_model" in patch or new.copilot_subagent_model != old.copilot_subagent_model:
        await run_on(MISC_FILES, sync_subagent_model, new)


def sync_subagent_model(cfg: WebappConfig) -> copilot_subagents.SyncResult:
    """Write the saved sub-agent model into Copilot's settings for every fleet repo's sub-agents."""
    return copilot_subagents.sync(
        cfg.copilot_subagent_model, copilot_subagents.repo_roots(cfg.projects_dir),
    )


@router.post("/api/settings/team-os-root", response_model=None)
async def set_team_os_root(request: Request) -> Any:
    """Repoint the Team OS root: the PC-or-tailnet gate, then a folder inside an approved root.

    It is its own route, not a ``POST /api/config`` key, because the root is
    where the tab reads skills and starts sessions; see :mod:`src.team_os.root`.
    """
    refusal = owner_setting_gate(request, "the Team OS folder")
    if refusal is not None:
        return refusal
    body = await maybe_json(request)
    try:
        folder = checked_team_os_root(body.get("team_os_dir"))
    except RootRefusal as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    cfg: WebappConfig = request.app.state.webapp_config
    request.app.state.webapp_config = update_webapp_config(team_os_dir=folder)
    logger.info("ℹ️ Team OS folder changed (%s -> %s)", cfg.team_os_dir, folder)
    return {"ok": True, "team_os_dir": folder}


@router.post("/api/settings/certificate")
async def create_certificate(request: Request) -> Dict[str, Any]:
    """Create a self-signed pair in webapp/certificates/ for this PC's names.

    409 when a certificate or key is already there: an existing pair, a
    Tailscale-issued one included, is never replaced. The webapp serves it
    from its next start.
    """
    app_config: AppConfig = request.app.state.app_config
    names = tls_certificate.machine_names(
        [private_network.current() or "", app_config.tailnet_host or ""]
    )
    try:
        await run_on(OUTBOUND, tls_certificate.create_self_signed, CERT_DIR, names)
    except tls_certificate.CertificateExists as exc:
        raise HTTPException(status_code=409, detail="a certificate already exists; nothing was changed") from exc
    except OSError as exc:
        logger.error(f"❌ certificate not created: {exc}")
        raise HTTPException(status_code=500, detail=f"certificate not created: {exc.strerror or redact(exc)}") from exc
    return {"ok": True, "serving": _serving_payload(request.app.state.webapp_config)}


@router.post("/api/settings/boot-autostart")
async def set_boot_autostart(request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    enabled = bool(body.get("enabled"))
    try:
        if enabled:
            boot_autostart.enable()
        else:
            boot_autostart.disable()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "boot_autostart_enabled": boot_autostart.is_enabled()}


@router.get("/api/settings/lid-keep-awake")
async def get_lid_keep_awake() -> Dict[str, Any]:
    """The active plan's lid close action, read live; a PC with no lid reports
    "unsupported". Its own route, not part of ``/api/config``: powercfg is a
    subprocess, and the boot and every settings save read the config."""
    return {"lid_keep_awake": await run_on(OUTBOUND, lid_keep_awake.payload)}


@router.post("/api/settings/lid-keep-awake")
async def set_lid_keep_awake(request: Request) -> Dict[str, Any]:
    """Set the active power plan's lid close action to Do nothing, or restore
    the values saved before. No elevation is needed, so a failure is a 400
    carrying the plain reason."""
    body = await maybe_json(request)
    change = lid_keep_awake.enable if bool(body.get("enabled")) else lid_keep_awake.disable
    try:
        await run_on(OUTBOUND, change)
    except lid_keep_awake.LidKeepAwakeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "lid_keep_awake": await run_on(OUTBOUND, lid_keep_awake.payload)}


def _config_error(cfg: WebappConfig) -> Optional[str]:
    """The settings banner's text, or ``None``.

    An unreadable file locks out every caller but the PC itself, so only the PC
    reads that one; a bad retention value only stops the sweep.
    """
    if cfg.load_error:
        return (
            f"{cfg.load_error}. Remote access is off until the file is fixed "
            "and the app restarted."
        )
    if cfg.retention_error:
        return (
            f"{cfg.retention_error}. No session files are deleted until the "
            "file is fixed and the app restarted."
        )
    return None


@router.get("/api/status")
async def status(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    tunnel_file = PROJECT_ROOT / "webapp" / "last_tunnel_url.txt"
    tunnel_url: Optional[str] = None
    if tunnel_file.exists():
        try:
            tunnel_url = tunnel_file.read_text(encoding="utf-8").strip() or None
        except OSError:
            tunnel_url = None
    return {
        "projects_dir": cfg.projects_dir,
        "apps_scan_root": cfg.apps_scan_root,
        "tunnel_url": tunnel_url,
        "tls": cert_present(),
        "terminal": terminal_reachability(request),
        # The PC load sheet's IP row; null until discovery has found one.
        "private_ip": private_network.current(),
        # What is wrong with the settings file; null when nothing is.
        "config_error": _config_error(cfg),
    }


@router.post("/api/status/refresh")
async def status_refresh() -> Dict[str, Any]:
    """Re-read this PC's private IP when the PC load sheet opens.

    ``discovery_ok`` false means nothing was found this time; the address is
    then the last one cached (null when there never was one).
    """
    discovery_ok = await run_on(OUTBOUND, private_network.refresh)
    return {"private_ip": private_network.current(), "discovery_ok": discovery_ok}
