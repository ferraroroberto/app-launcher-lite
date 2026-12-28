"""Team OS tab — one-tap skill launch + read-only private-content browser.

The Team OS tab is ~80% a clone of the Coding tab,
specialised to the skills of one or more skill sources (``src.team_os.sources``;
without a saved list, the engine checkout at ``team_os_dir``):

    GET  /api/team-os/skills                  → list skills by source (public, token-gated)
    POST /api/team-os/favorites               → pin / unpin a skill (public)
    POST /api/team-os/sources/{src}/skills/{id}/launch
                                              → spawn a GitHub Copilot CLI
                                                 session that auto-invokes
                                                 /<skill> [args] (public);
                                                 /skills/{id}/launch is the
                                                 first source's alias
    GET  /api/team-os/skills/{id}/files        → file tree   (private network + passkey)
    GET  /api/team-os/file?path=…              → file content (private network + passkey)
    GET  /api/team-os/sources/{src}/skills/{id}/conversations?q=
                                              → captured conversations (private network + passkey)
    POST /api/team-os/sources/{src}/skills/{id}/conversations/rename
                                              → name one, and the sessions on it (private network + passkey)
    POST /api/team-os/sources/{src}/skills/{id}/conversations/resume
                                              → resume one on its session id (private network + passkey)
    POST /api/team-os/sources/{src}/skills/{id}/conversations/pin
                                              → pin / unpin one (private network + passkey)

Launch reuses the Coding tab's session-host / ConPTY machinery wholesale
(:func:`src.launching.launcher.spawn_claude_session`, agent ``copilot`` — Copilot
reads ``.github/skills`` and ``.claude/skills`` and supports ``/skill``
invocation); only three
things differ: the cwd is the source's working folder (so the project skills
resolve), the model comes from the tab's model combo (config-driven, from
``copilot_models``), and ``/<skill>`` is passed as the first prompt
(``-i``), followed by one line of ``args`` that ``validate_args`` accepted.
**No** other free text is interpolated into the launch — the user types the
rest into the live terminal once the skill reports ready.

The two content endpoints surface private, gitignored knowledge
(``context/`` ``memory/`` ``examples/`` ``conversations/`` + the shared
``identity/``). They are gated like the live terminal — refused over the
Cloudflare tunnel, private-network-only, passkey-required (see
``src/middleware/routes.py``) — and the file-content endpoint is
**path-jailed** to the source's skills folder and the targets of the links it keeps to
a pack's skill and identity folders (the jail is the whole security story
for an endpoint that reads arbitrary files under a root).
"""

from __future__ import annotations

import logging
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import MISC_FILES, SESSION_HOST, run_on
from app.webapp.routers._helpers import (
    audit_off_loop,
    audit_session_start_and_maybe_mirror,
    client_ip,
    ensure_copilot_remote,
    maybe_json,
    safe_int,
    spawn_session_or_400,
)
from app.webapp.routers.settings import team_os_live
from src import audit
from src.clients import session as session_client
from src.launching.flags import (
    build_copilot_flags,
    build_resume_flags,
    copilot_prompt_flag,
    unknown_model_detail,
)
from src.launching.launcher import open_local_terminal_window, spawn_claude_session
from src.skill_repo.files import (
    TEXT_SUFFIXES,
    rel_to_root,
    renamed,
    sanitize_slug,
    walk_files,
)
from src.skill_repo.recap import recap_status as skill_repo_recap_status
from src.skill_repo.skills import Skill, scan_skills
from src.team_os import last_session as last_session_mod
from src.team_os import ledger, live_state, titles
from src.team_os.history import list_conversations, resumable_session
from src.team_os.linked_repo import LinkedSkillRepo
from src.team_os.sources import (
    ArgsError,
    SkillSource,
    find_source,
    resolve_sources,
    skill_key,
    validate_args,
)
from src.webapp_config import WebappConfig, update_webapp_config

logger = logging.getLogger(__name__)
router = APIRouter()

# Cap a single file read so a stray huge file can't blow up the phone.
_MAX_FILE_BYTES = 256 * 1024

# --- weekly recap -----------------------------------------
# The recap is the ``_recap`` infra skill; it is underscore-prefixed, so
# ``scan_skills`` deliberately skips it and the normal skill-launch route
# can't reach it. The Team OS tab surfaces it as a dedicated "Weekly recap"
# tile instead: a staleness badge driven by the ledger's mtime, and a launch
# that invokes ``/weekly-recap`` (the interactive review). A safe literal slug
# (validated by construction — matches ``skill_repo.skills.SKILL_SLUG_RE``); if the
# skill is ever renamed the tile 404s visibly rather than launching the wrong
# thing.
# The launch model comes from the tab's board-style combo: "" (Default —
# let Copilot pick auto, works on any tenant) plus the config-driven
# ``copilot_models`` list. The default is deliberately "" rather than the
# persisted ``copilot_model`` so a bare tap can never hit a tenant-gated id.


def _resolve_launch_model(cfg: WebappConfig, body: Dict[str, Any]) -> str:
    """Resolve the per-launch Copilot model from the request body.

    Allowed values: ``""`` / ``"default"`` (→ ``""``, Copilot auto) or any
    entry of ``cfg.copilot_models``. Anything else is a 400, not a silent
    fallback. Absent → "" (Default).
    """
    raw = body.get("model")
    if raw is None:
        return ""
    model = str(raw).strip()
    if model.lower() in ("", "default"):
        return ""
    if model not in cfg.copilot_models:
        raise HTTPException(status_code=400, detail=unknown_model_detail(model))
    return model


_RECAP_COMMAND = "weekly-recap"


def _source(cfg: WebappConfig, source_id: Optional[str] = None) -> SkillSource:
    """The skill source named ``source_id`` (the first one when empty), or 404."""
    source = find_source(cfg, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail=f"unknown skill source: {source_id}")
    return source


def _repo(cfg: WebappConfig, source_id: Optional[str] = None) -> LinkedSkillRepo:
    """A source's checkout as the shared library's config record, following its pack links."""
    return _source(cfg, source_id).repo


# --------------------------------------------------------------- helpers


def _skill_to_api(
    skill: Skill, repo: LinkedSkillRepo, favorites: frozenset = frozenset(),
    last_launched: Optional[Dict[str, float]] = None, key: Optional[str] = None,
    last_sessions: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """API shape for one skill tile.

    ``key`` is what pins and the ledger call the skill (``skill_key``), its
    folder id when not given. ``last_launched`` is the epoch second this app
    last started the skill, or ``None`` when it never has (the ledger's
    meaning, not a conversation's). ``last_session`` is whether the
    conversation of that launch can be resumed (``src.team_os.last_session``):
    ``resumable``, ``gone``, ``unknown`` or ``none``; the id itself never leaves
    the server.
    """
    key = key or skill.id
    last_session = last_session_mod.NONE
    if last_sessions is not None:
        last_session = last_session_mod.resolve(key, last_sessions)[0]
    skill_md = skill.skill_dir / "SKILL.md"
    skill_md_rel = (repo.rel(skill_md) or None) if skill_md.is_file() else None
    return {
        "id": skill.id,
        "key": key,
        "name": skill.name,
        "command": skill.command,
        "description": skill.description,
        "skill_md": skill_md_rel,
        "is_favorite": key in favorites,
        "last_launched": (last_launched or {}).get(key),
        "last_session": last_session,
    }


def _resolve_skill(source: SkillSource, skill_id: str) -> Skill:
    """Find a skill by folder id from the source's live scan, or 404.

    The launch slash-command is re-derived here from the validated scan
    (``skill.command``) — never taken from the URL — so a crafted path
    param can't reach the command line.
    """
    skill = next(
        (s for s in scan_skills(Path(source.skills_dir), source.repo.skill_subdirs) if s.id == skill_id), None
    )
    if skill is None:
        raise HTTPException(status_code=404, detail=f"unknown skill: {skill_id}")
    return skill


def _launch_args(body: Dict[str, Any]) -> str:
    """The one line of arguments a launch carries, or a 400 saying why not."""
    try:
        return validate_args(body.get("args"))
    except ArgsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


async def _spawn_skill_session(
    cfg: WebappConfig,
    request: Request,
    cwd: Path,
    *,
    flags: str,
    name: str,
    kind: str,
    model: str,
    resume: bool,
    audit_skill: str,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    """Spawn a copilot session in a source's working folder, audit it, mirror to PC, shape the reply.

    The shared tail of the skill-launch and recap-launch routes: each has
    already resolved the copilot ``flags`` (model + the bare ``/<command>``)
    and the session ``kind``; this runs the spawn + audit + optional PC mirror
    identically and returns the common response fields. The caller
    prepends its own ``launched`` id.
    """
    # The phone passes its real terminal size: a skill streams
    # output the moment the PTY spawns, so spawning at the legacy 40×120
    # poured 120-col text that re-wrapped into garble when the overlay's
    # first fit() shrank the PTY to phone width. Same contract as the
    # Coding-tab launch route; ignored for kind="remote".
    rows = safe_int(body, "rows", 40)
    cols = safe_int(body, "cols", 120)
    await ensure_copilot_remote(cfg, "copilot")
    session = await spawn_session_or_400(
        spawn_claude_session,
        cwd,
        name,
        flags,
        cfg.session_host_port,
        kind,
        "copilot",
        rows,
        cols,
        history_lines=cfg.terminal_history_lines,
    )

    sid = str(session.get("session_id") or "")
    await audit_session_start_and_maybe_mirror(
        cfg, request, body,
        sid=sid, agent="copilot", name=name, project=str(cwd),
        resume=resume, skill=audit_skill, audit_mod=audit,
        mirror_fn=open_local_terminal_window,
        kind=kind,
        mirror=kind == "pty",
    )

    return {
        "name": name,
        "agent": "copilot",
        "mode": kind,
        "model": model,
        "resume": resume,
        "session": session,
    }


# ----------------------------------------------------------------- routes


async def _record_launch(skill_id: str, session_id: str) -> None:
    """Stamp the skill's launch and its conversation; a ledger that cannot be written never fails the launch."""
    try:
        await run_on(MISC_FILES, ledger.record_launch, skill_id)
        await run_on(MISC_FILES, last_session_mod.record, skill_id, session_id)
    except OSError as exc:
        logger.warning("⚠️ team os launch not recorded for %s: %s", skill_id, exc.__class__.__name__)


async def _last_session_or_409(key: str, name: str) -> str:
    """The recorded conversation of a skill's last launch, or a 409 saying why it cannot be resumed."""
    state, session_id = await run_on(MISC_FILES, last_session_mod.resolve, key)
    if state == last_session_mod.RESUMABLE:
        return session_id
    reasons = {
        last_session_mod.NONE: f"no conversation of {name} was started from this app yet",
        last_session_mod.GONE: f"the last conversation of {name} is no longer on this PC",
        last_session_mod.UNKNOWN: f"could not check whether the last conversation of {name} is still on this PC",
    }
    logger.info("ℹ️ team os resume last refused: skill=%s state=%s", key, state)
    raise HTTPException(status_code=409, detail=reasons[state])


@router.get("/api/team-os/skills")
async def list_skills(request: Request) -> Dict[str, Any]:
    """List the skills of every source, live and alphabetical (public, token-gated).

    ``groups`` has one entry per source, each with its own ``available`` (``False``
    when no skills dir exists under it); ``skills`` and ``team_os_dir`` are the
    first source's, for a client that predates sources. Top-level ``available`` is
    ``False`` only when no source has a skills dir — the tab then shows
    disabled, the same way the Coding tab handles a missing projects_dir.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    sources = resolve_sources(cfg)
    favorites = frozenset(cfg.team_os_favorites)
    last_launched = ledger.read_last_launched()
    last_sessions = last_session_mod.read_all()
    groups = []
    for source in sources:
        skills_root = Path(source.skills_dir)
        repo = source.repo
        available = bool(repo.skills_dirs())
        groups.append({
            "source": source.id,
            "label": source.label,
            "cwd": source.cwd,
            "available": available,
            "skills": [
                _skill_to_api(
                    s, repo, favorites, last_launched, skill_key(source, sources[0], s.id), last_sessions,
                )
                for s in scan_skills(skills_root, repo.skill_subdirs)
            ] if available else [],
        })
    return {
        "skills": groups[0]["skills"],
        "team_os_dir": cfg.team_os_dir,
        "available": any(g["available"] for g in groups),
        "groups": groups,
    }


@router.post("/api/team-os/favorites")
async def toggle_skill_favorite(request: Request) -> Dict[str, Any]:
    """Pin or unpin a Team OS skill to the top of the list.

    Body: ``{"id": "<skill-id>", "favorite": true|false}``. Idempotent like the
    Coding tab's ``POST /api/claude-code/favorites``: pinning a pinned skill (or
    unpinning an absent one) is a 200 no-op, so a double tap cannot corrupt the
    list. The id is not checked against the scan: a stale id matches nothing
    when the list is drawn.
    """
    body = await maybe_json(request)
    skill_id = str(body.get("id") or "").strip()
    if not skill_id:
        raise HTTPException(status_code=400, detail="missing skill id")
    cfg: WebappConfig = request.app.state.webapp_config
    favorites = [f for f in cfg.team_os_favorites if f != skill_id]
    if bool(body.get("favorite")):
        favorites.append(skill_id)
    new_cfg = update_webapp_config(team_os_favorites=favorites)
    request.app.state.webapp_config = new_cfg
    return {"ok": True, "team_os_favorites": new_cfg.team_os_favorites}


@router.get("/api/team-os/recap-status")
async def recap_status(request: Request) -> Dict[str, Any]:
    """Weekly-recap staleness for the Team OS tab tile (public, token-gated).

    Reports how long since the recap ledger was last written (the user's most
    recent promotion in review) as a badge ``staleness`` state, plus whether a
    headless draft is pending review. Read-only: one ``stat`` of the ledger + a
    glob of the proposals dir, both inside the first source's folder — no new
    file-read surface. ``available`` is ``False`` when team-os isn't checked
    out, so the tile hides, exactly like the skills list.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    return skill_repo_recap_status(_repo(cfg))


@router.post("/api/team-os/recap/launch")
async def launch_recap(request: Request) -> Dict[str, Any]:
    """Launch a copilot session that invokes ``/weekly-recap`` (review) in team-os.

    The Weekly-recap tile's 🚀 — the interactive **review** half of the recap.
    Body: ``{"mode": "pty"|"remote", "model": str}``
    (``model`` ∈ "" (Default) + ``copilot_models``). The drafting half runs
    headless on a schedule (the recap-draft Job), so this tile is review-only:
    no ``/weekly-recap draft`` and no resume. cwd is the first source's working
    folder; the first prompt (``-i``) is a bare ``/weekly-recap``.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    cwd = _working_folder(_source(cfg))

    body = await maybe_json(request)
    mode = str(body.get("mode") or "pty").strip().lower()
    model = _resolve_launch_model(cfg, body)

    # An all-default copilot flag set can be empty — join skips the gap so
    # the launch line never starts with a stray space.
    flags = " ".join(
        p for p in (
            build_copilot_flags(cfg, model_override=model),
            copilot_prompt_flag(f"/{_RECAP_COMMAND}"),
        ) if p
    )
    kind = "remote" if mode == "remote" else "pty"
    result = await _spawn_skill_session(
        cfg, request, cwd,
        flags=flags, name=_RECAP_COMMAND, kind=kind, model=model, resume=False,
        audit_skill="_recap", body=body,
    )
    return {"launched": _RECAP_COMMAND, **result}


def _working_folder(source: SkillSource) -> Path:
    """The folder a source's sessions start in, or a 400 when it is gone."""
    cwd = Path(source.cwd)
    if not cwd.is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"the working folder of {source.label} does not exist: {source.cwd}",
        )
    return cwd


@router.post("/api/team-os/skills/{skill_id}/launch")
async def launch_skill(skill_id: str, request: Request) -> Dict[str, Any]:
    """Launch a skill of the first source: the route older clients call.

    The same launch as :func:`launch_source_skill`, for the first source.
    """
    return await _launch_skill(request, None, skill_id)


@router.post("/api/team-os/sources/{source_id}/skills/{skill_id}/launch")
async def launch_source_skill(source_id: str, skill_id: str, request: Request) -> Dict[str, Any]:
    """Launch a copilot session that auto-invokes ``/<skill>`` from a skill source.

    Body: ``{"mode": "pty"|"remote", "model": str, "resume": bool, "args": str}``
    (``model`` ∈ "" (Default) + ``copilot_models``). The cwd is the source's working
    folder; the model comes from the tab's combo; the first prompt (``-i``) is
    ``/<skill>``, followed by ``args`` when given: one line, checked by
    ``validate_args`` (a 400 says why not). Mirrors the Coding tab's coding launch
    (PTY streamed to the phone vs. detached console window, + PC mirror window +
    audit). An unknown source is a 404.

    Resume reopens Copilot's own native session picker instead
    of invoking the skill: it **drops the ``/<skill>`` prompt** (and ``args``)
    and launches via the shared resume path (``build_resume_flags`` → ``--resume``
    with no id, the same shape the Coding tab's ``apps.py`` uses). Resume is
    orthogonal to Detached (matching the Coding tab): the
    requested ``mode`` still decides where the picker renders — a detached
    console window (``mode="remote"``) or a streamed PTY (``mode="pty"``).

    ``resume_last: true`` reopens the conversation this app's last launch of the
    skill created (``--resume <id>``, no prompt), the id read from the server's
    own record. When that conversation is gone from this PC, or none was
    recorded, the answer is a 409 saying so and nothing is spawned.
    """
    return await _launch_skill(request, source_id, skill_id)


async def _launch_skill(request: Request, source_id: Optional[str], skill_id: str) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    source = _source(cfg, source_id)
    cwd = _working_folder(source)
    skill = _resolve_skill(source, skill_id)

    body = await maybe_json(request)
    mode = str(body.get("mode") or "pty").strip().lower()
    model = _resolve_launch_model(cfg, body)
    resume_last = bool(body.get("resume_last", False))
    resume = bool(body.get("resume", False)) or resume_last
    args = _launch_args(body)
    key = skill_key(source, resolve_sources(cfg)[0], skill.id)

    # Model override is per-launch (the tab's model combo); the rest of the
    # flags (autopilot / context / effort / allow-all) come from the shared
    # Coding options. /<skill> is appended as copilot's ``-i`` first prompt —
    # skill.command is a validated slug and args passed validate_args, so
    # nothing in the quoted prompt is free text. On Resume we drop the prompt
    # and launch through the agent's native resume path instead: `copilot
    # --resume` with no session id opens Copilot's own session picker over the PTY.
    # Resume last names the conversation this app's last launch of the skill
    # created, so the id comes from the server's own record, never the request.
    # A launch picks its Copilot session id up front (``--session-id``) so that
    # record needs no guessing afterwards.
    session_id = ""
    if resume_last:
        session_id = await _last_session_or_409(key, skill.name)
        flags = build_resume_flags(cfg, "copilot", model_override=model, session_id=session_id)
    elif resume:
        flags = build_resume_flags(cfg, "copilot", model_override=model)
    else:
        session_id = last_session_mod.new_session_id()
        prompt = f"/{skill.command} {args}" if args else f"/{skill.command}"
        flags = " ".join(
            p for p in (
                build_copilot_flags(cfg, model_override=model),
                f"--session-id {session_id}",
                copilot_prompt_flag(prompt),
            ) if p
        )

    # Detached and Resume are orthogonal (matching the Coding
    # tab): the requested mode decides where the session renders — a detached
    # console (remote) or a streamed PTY — independent of resume.
    kind = "remote" if mode == "remote" else "pty"
    result = await _spawn_skill_session(
        cfg, request, cwd,
        flags=flags, name=skill.name, kind=kind, model=model, resume=resume,
        audit_skill=skill.id, body=body,
    )
    # A resume only opens Copilot's picker or an older conversation, so it does not count as launching the skill.
    if not resume:
        await _record_launch(key, session_id)
    logger.info(
        "ℹ️ team os launch: source=%s skill=%s args=%s resume=%s resume_last=%s",
        source.id, skill.id, "yes" if args else "no", resume, resume_last,
    )
    return {"launched": skill.id, "source": source.id, "resume_last": resume_last, **result}


@router.get("/api/team-os/skills/{skill_id}/files")
async def list_skill_files(skill_id: str, request: Request) -> Dict[str, Any]:
    """File tree for a skill's content (private network + passkey, gated upstream).

    Returns the skill's own files (public ``SKILL.md`` / ``description.md``
    / ``maintenance.md`` and the private ``context`` / ``memory`` /
    ``examples`` / ``conversations`` subtrees) plus the shared
    ``identity/``. Each entry's ``path`` is relative to the source's skills
    folder (``?source=<id>``, the first source when absent) — the only thing
    the file-content endpoint accepts.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    source = _source(cfg, request.query_params.get("source"))
    repo = source.repo
    skill = _resolve_skill(source, skill_id)

    files: List[Dict[str, str]] = []
    # Walked from the real folders: the skill's and the identity's may be links into a pack.
    files.extend(walk_files(skill.skill_dir.resolve(), repo, category=None))
    identity = repo.identity_root()
    if identity is not None:
        files.extend(walk_files(identity, repo, category="identity"))
    return {
        "skill": _skill_to_api(skill, repo),
        "files": files,
    }


@router.get("/api/team-os/file")
async def get_file(request: Request) -> Dict[str, Any]:
    """Return a single file's text content (private network + passkey, path-jailed).

    ``path`` is relative to the skills folder of the source named by ``?source=``
    (the first when absent); anything escaping that root (absolute paths, ``..``
    traversal) is rejected — the jail is the whole security story here.
    Non-text / oversized files are refused.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    rel = request.query_params.get("path", "")
    resolved = _repo(cfg, request.query_params.get("source")).resolve(rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes the skills folder")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if resolved.suffix.lower() not in TEXT_SUFFIXES:
        raise HTTPException(status_code=415, detail="not a text file")
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    truncated = len(raw) > _MAX_FILE_BYTES
    content = raw[:_MAX_FILE_BYTES].decode("utf-8", errors="replace")
    await audit_off_loop(
        audit.audit_event,
        "teamos_read", path=rel, bytes=len(raw), client=client_ip(request)
    )
    return {"path": rel, "name": resolved.name, "content": content, "truncated": truncated}


@router.delete("/api/team-os/file")
async def delete_file(request: Request) -> Dict[str, Any]:
    """Delete a single **conversation log** (private network + passkey, path-jailed).

    Deliberately narrow: only files under a skill's ``conversations/``
    directory can be deleted — never source files (``SKILL.md``,
    ``description.md``, …) or any other private dir. The path is jailed to
    the source's skills folder (``?source=``) first, then required to live under
    ``<skills root>/<skill>/conversations/``. Used by the browser's
    edit-mode 🗑️ to declutter trial-run logs.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    rel = request.query_params.get("path", "")
    repo = _repo(cfg, request.query_params.get("source"))
    resolved = repo.resolve(rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes the skills folder")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if not repo.is_conversation_file(resolved):
        raise HTTPException(
            status_code=403,
            detail="only conversation logs can be deleted",
        )
    try:
        resolved.unlink()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await audit_off_loop(
        audit.audit_event, "teamos_delete", path=rel, client=client_ip(request)
    )
    return {"deleted": rel}


@router.post("/api/team-os/file/rename")
async def rename_file(request: Request) -> Dict[str, Any]:
    """Rename a single **conversation log**, keeping its date prefix.

    Body: ``{"path": <rel>, "slug": <new words>}`` (private network + passkey,
    path-jailed). Same narrow guard as delete — only files under a skill's
    ``conversations/`` (never source files or the ``.gitkeep`` placeholder).
    The new name keeps the existing ``YYYY-MM-DD-HHMM-`` prefix and
    extension; only the slug after it is replaced (sanitised server-side, so
    a crafted slug can't traverse out). Refuses to clobber an existing file.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    rel = str(body.get("path") or "")
    slug = sanitize_slug(body.get("slug") or "")

    repo = _repo(cfg, str(body.get("source") or "") or request.query_params.get("source"))
    resolved = repo.resolve(rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes the skills folder")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if not repo.is_conversation_file(resolved):
        raise HTTPException(
            status_code=403, detail="only conversation logs can be renamed"
        )
    if not slug:
        raise HTTPException(status_code=400, detail="name cannot be empty")

    target = resolved.with_name(renamed(resolved.name, slug))
    new_rel = rel_to_root(repo, target)
    if target == resolved:
        # Same slug — a no-op; report success without touching disk.
        return {"renamed": rel, "to": new_rel, "name": target.name}
    if target.exists():
        raise HTTPException(
            status_code=409, detail="a file with that name already exists"
        )
    try:
        resolved.rename(target)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    _move_conversation_pin(request, str(body.get("source") or "") or request.query_params.get("source"), rel,
                           target.name)
    await audit_off_loop(
        audit.audit_event,
        "teamos_rename", path=rel, to=new_rel, client=client_ip(request)
    )
    return {"renamed": rel, "to": new_rel, "name": target.name}


def _conversation_pin(cfg: WebappConfig, source: SkillSource, skill_id: str, file_name: str) -> str:
    """A conversation's pin entry, ``<skill key>/<capture file>``."""
    return f"{skill_key(source, resolve_sources(cfg)[0], skill_id)}/{file_name}"


def _move_conversation_pin(request: Request, source_id: Optional[str], rel: str, new_name: str) -> None:
    """A renamed capture keeps its pin: the entry follows the file's new name."""
    cfg: WebappConfig = request.app.state.webapp_config
    parts = rel.replace("\\", "/").split("/")
    if "conversations" not in parts[1:]:
        return
    skill_id = parts[parts.index("conversations", 1) - 1]
    source = _source(cfg, source_id)
    old = _conversation_pin(cfg, source, skill_id, parts[-1])
    if old not in cfg.team_os_conversation_pins:
        return
    new = _conversation_pin(cfg, source, skill_id, new_name)
    pins = [new if pin == old else pin for pin in cfg.team_os_conversation_pins]
    request.app.state.webapp_config = update_webapp_config(team_os_conversation_pins=pins)


async def _live_sessions(cfg: WebappConfig) -> Optional[List[Dict[str, Any]]]:
    """The session host's sessions, or ``None`` when it cannot be asked: unknown, never none."""
    try:
        return await run_on(SESSION_HOST, session_client.list_sessions, cfg.session_host_port)
    except session_client.SessionHostError as exc:
        logger.info("ℹ️ team os history read without live sessions: %s", exc.__class__.__name__)
        return None


# ----------------------------------------------------------- conversation history
# One skill's captured conversations, searched and resumed (private network + passkey:
# the list holds the text of past conversations and the resume spawns a session). The
# captures are read through the shared library's "copilot" history source, and a
# resume's session id comes from the capture's own header, never from the request.


@router.get("/api/team-os/sources/{source_id}/skills/{skill_id}/conversations")
async def list_skill_conversations(source_id: str, skill_id: str, request: Request) -> Dict[str, Any]:
    """The skill's captured conversations, newest first, filtered by ``?q=`` when given.

    ``available`` is ``False`` when the skill has no ``conversations/`` folder; an
    empty list with ``available`` true means it has one and nothing is in it (or
    nothing matches). ``indexed`` says whether the capture pipeline's digest was
    there to title the rows, ``truncated`` that older captures were left out.
    Each row carries ``pinned``, ``live`` (``src.team_os.live_state``) and
    ``live_now`` (a session the Live now group shows holds it), from one
    session-host read. A title of the owner's (``src.team_os.titles``) outranks
    the digest's.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    source = _source(cfg, source_id)
    skill = _resolve_skill(source, skill_id)
    query = request.query_params.get("q", "")
    prefix = _conversation_pin(cfg, source, skill.id, "")
    pinned = frozenset(p[len(prefix):] for p in cfg.team_os_conversation_pins if p.startswith(prefix))
    owned = await run_on(MISC_FILES, titles.conversation_titles)
    result = await run_on(
        MISC_FILES, list_conversations, skill.skill_dir.resolve(), source.repo.rel, query, None, pinned, owned,
    )
    sessions = await _live_sessions(cfg)
    listed = await run_on(MISC_FILES, team_os_live.team_os_sessions, cfg)
    await run_on(MISC_FILES, live_state.mark_live, cfg, result["conversations"], sessions, listed)
    # The query is the owner's own words about private work: audited as a fact, never as text.
    await audit_off_loop(
        audit.audit_event, "teamos_history", skill=skill.id, searched=bool(query.strip()),
        count=len(result["conversations"]), client=client_ip(request),
    )
    return {"skill": skill.id, "source": source.id, **result}


@router.post("/api/team-os/sources/{source_id}/skills/{skill_id}/conversations/resume")
async def resume_skill_conversation(source_id: str, skill_id: str, request: Request) -> Dict[str, Any]:
    """Reopen one captured conversation in a Copilot session on its own session id.

    Body: ``{"file": <capture file name>, "mode": "pty"|"remote", "model": str}``.
    A capture whose identity the library cannot prove, or whose Copilot session is
    gone from this PC, is a 409 with the reason and nothing is spawned. One a live
    session already holds is answered with that session (``already_open``), and
    when the session host cannot say, nothing is spawned either.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    source = _source(cfg, source_id)
    cwd = _working_folder(source)
    skill = _resolve_skill(source, skill_id)
    body = await maybe_json(request)
    file_name = str(body.get("file") or "")
    model = _resolve_launch_model(cfg, body)
    found = await run_on(MISC_FILES, resumable_session, skill.skill_dir.resolve(), file_name)
    if "sid" not in found:
        logger.info("ℹ️ team os history resume refused: skill=%s", skill.id)
        raise HTTPException(status_code=409, detail=found["error"])
    sessions = await _live_sessions(cfg)
    if sessions is None:
        raise HTTPException(status_code=409, detail="Could not check whether this conversation is already open.")
    attached, _ = await run_on(MISC_FILES, live_state.attached_sessions, cfg, sessions)
    owners = attached.get(found["sid"].lower())
    if owners:
        return {
            "launched": skill.id, "source": source.id, "conversation": file_name,
            "already_open": True, "session": owners[-1][0],
        }
    kind = "remote" if str(body.get("mode") or "pty").strip().lower() == "remote" else "pty"
    result = await _spawn_skill_session(
        cfg, request, cwd,
        flags=build_resume_flags(cfg, "copilot", model_override=model, session_id=found["sid"]),
        name=skill.name, kind=kind, model=model, resume=True, audit_skill=skill.id, body=body,
    )
    title = (await run_on(MISC_FILES, titles.conversation_titles)).get(found["sid"].lower())
    if title:
        # The session opens under the conversation's name.
        await _name_sessions(cfg, [result["session"]], title)
    logger.info("ℹ️ team os history resume: source=%s skill=%s", source.id, skill.id)
    return {"launched": skill.id, "source": source.id, "conversation": file_name, **result}


async def _name_sessions(cfg: WebappConfig, sessions: List[Dict[str, Any]], title: str) -> bool:
    """Name each session ``title``; ``False`` when any could not be named."""
    named = True
    for sess in sessions:
        sid = str(sess.get("session_id") or "")
        try:
            await run_on(SESSION_HOST, session_client.rename, cfg.session_host_port, sid, title)
        except session_client.SessionHostError as exc:
            logger.warning("⚠️ team os rename: session %s not renamed (%s)", sid[:8], exc.__class__.__name__)
            named = False
    return named


@router.post("/api/team-os/sources/{source_id}/skills/{skill_id}/conversations/rename")
async def rename_skill_conversation(source_id: str, skill_id: str, request: Request) -> Dict[str, Any]:
    """Name one conversation: ``{"file": "<capture>.md", "title": "..."}``.

    An empty title removes the owner's name, so the digest's is back; it leaves
    a session's name alone. ``session_sync`` is ``synced``, ``none`` (no live
    session holds it) or ``failed`` (saved, but a session keeps its old name or
    the session host could not be asked). The capture's file is not renamed.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    skill = _resolve_skill(_source(cfg, source_id), skill_id)
    body = await maybe_json(request)
    found = await run_on(
        MISC_FILES, resumable_session, skill.skill_dir.resolve(), str(body.get("file") or ""))
    conversation = found.get("sid", "").lower()
    if not conversation:
        raise HTTPException(status_code=409, detail=found["error"])
    title = titles.clean(body.get("title"))
    if not await run_on(MISC_FILES, titles.set_title, conversation, title):
        raise HTTPException(status_code=500, detail="The name could not be saved.")
    sync = "none"
    if title:
        sessions = await _live_sessions(cfg)
        if sessions is None:
            sync = "failed"
        else:
            attached, _ = await run_on(MISC_FILES, live_state.attached_sessions, cfg, sessions)
            owners = [sess for sess, _status in attached.get(conversation, [])]
            if owners:
                sync = "synced" if await _name_sessions(cfg, owners, title) else "failed"
    await audit_off_loop(audit.audit_event, "teamos_convo_rename", skill=skill.id, client=client_ip(request))
    return {"ok": True, "title": title, "session_sync": sync}


@router.post("/api/team-os/sources/{source_id}/skills/{skill_id}/conversations/pin")
async def pin_skill_conversation(source_id: str, skill_id: str, request: Request) -> Dict[str, Any]:
    """Pin or unpin one capture: ``{"file": "<capture>.md", "pinned": true|false}``.

    The skill pins' contract: idempotent, and a stale name matches nothing.
    ``file`` must be a bare capture name, so an entry always names one skill's file.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    source = _source(cfg, source_id)
    skill = _resolve_skill(source, skill_id)
    body = await maybe_json(request)
    file_name = str(body.get("file") or "")
    # A Windows path splits on both slashes, so this refuses either kind.
    if not file_name.lower().endswith(".md") or PureWindowsPath(file_name).name != file_name:
        raise HTTPException(status_code=400, detail="file is not a conversation capture name")
    if not isinstance(body.get("pinned"), bool):
        raise HTTPException(status_code=400, detail='send {"file": "...", "pinned": true or false}')
    entry = _conversation_pin(cfg, source, skill.id, file_name)
    pins = [pin for pin in cfg.team_os_conversation_pins if pin != entry]
    if body["pinned"]:
        pins.append(entry)
    request.app.state.webapp_config = update_webapp_config(team_os_conversation_pins=pins)
    return {"ok": True, "file": file_name, "pinned": body["pinned"]}
