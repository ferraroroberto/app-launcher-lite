"""Team OS tab — one-tap skill launch + read-only private-content browser.

The Team OS tab is ~80% a clone of the Coding tab,
specialised to the skills in the sibling ``team-os`` repo:

    GET  /api/team-os/skills                  → list skills (public, token-gated)
    POST /api/team-os/skills/{id}/launch      → spawn a GitHub Copilot CLI
                                                 session that auto-invokes
                                                 /<skill> (public)
    GET  /api/team-os/skills/{id}/files        → file tree   (private network + passkey)
    GET  /api/team-os/file?path=…              → file content (private network + passkey)

Launch reuses the Coding tab's session-host / ConPTY machinery wholesale
(:func:`src.launching.launcher.spawn_claude_session`, agent ``copilot`` — Copilot
reads ``.github/skills`` and ``.claude/skills`` and supports ``/skill``
invocation); only three
things differ: the cwd is always ``team_os_dir`` (so the project skills
resolve), the model comes from the tab's model combo (config-driven, from
``copilot_models``), and a bare ``/<skill>`` slash-command is passed as
the first prompt (``-i``). **No** free text is ever interpolated into the
launch — the user types their input into the live terminal once the skill
reports ready.

The two content endpoints surface private, gitignored knowledge
(``context/`` ``memory/`` ``examples/`` ``conversations/`` + the shared
``identity/``). They are gated like the live terminal — refused over the
Cloudflare tunnel, private-network-only, passkey-required (see
``src/middleware/routes.py``) — and the file-content endpoint is
**path-jailed** to ``team_os_dir`` (the jail is the whole security story
for an endpoint that reads arbitrary files under a root).
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request

from app.webapp.routers._helpers import (
    audit_off_loop,
    audit_session_start_and_maybe_mirror,
    client_ip,
    ensure_copilot_remote,
    maybe_json,
    safe_int,
    spawn_session_or_400,
)
from src import audit
from src.launching.flags import (
    build_copilot_flags,
    build_resume_flags,
    copilot_prompt_flag,
    unknown_model_detail,
)
from src.launching.launcher import open_local_terminal_window, spawn_claude_session
from src.life_os.stat_cache import DirListingCache
from src.scanner import Skill, scan_skills, skills_dirs_for
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

# Files surfaced by the content browser — text-ish only; everything else
# (images, binaries) is skipped. No suffix is treated as text too (some
# notes files carry none).
_TEXT_SUFFIXES = frozenset(
    {"", ".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".csv", ".log"}
)
# Cap a single file read so a stray huge file can't blow up the phone.
_MAX_FILE_BYTES = 256 * 1024
# Directory names never walked for the browser (VCS / caches).
_BROWSE_SKIP_DIRS = frozenset({".git", "__pycache__", ".venv", "node_modules"})

# --- weekly recap -----------------------------------------
# The recap is the ``_recap`` infra skill; it is underscore-prefixed, so
# ``scan_skills`` deliberately skips it and the normal skill-launch route
# can't reach it. The Team OS tab surfaces it as a dedicated "Weekly recap"
# tile instead: a staleness badge driven by the ledger's mtime, and a launch
# that invokes ``/weekly-recap`` (the interactive review). A safe literal slug
# (validated by construction — matches ``scanner._SKILL_SLUG_RE``); if the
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
# Both paths are inside the ``_recap`` skill folder. The ledger is (re)written
# only when the user promotes a recap in review, so its mtime is "when the
# memory was last curated" — exactly the staleness clock.
_RECAP_LEDGER_REL = "memory/ledger.json"
# Headless drafts awaiting review land here (gitignored on the team-os side).
_RECAP_PROPOSALS_REL = "proposals"
# The tile polls recap-status; the proposals folder changes once a week.
_proposals_cache = DirListingCache()
# Staleness thresholds in days: amber past DUE, red past OVERDUE.
_RECAP_DUE_DAYS = 7
_RECAP_OVERDUE_DAYS = 14


def _recap_staleness(age_days: Optional[float]) -> str:
    """Map a ledger age in days to a badge state.

    ``never`` (no ledger yet) → ``fresh`` (≤7d) → ``due`` (>7d, amber) →
    ``overdue`` (>14d, red). The boundaries are inclusive of the lower band:
    exactly 7.0 days is still ``fresh``, just over is ``due``.
    """
    if age_days is None:
        return "never"
    if age_days > _RECAP_OVERDUE_DAYS:
        return "overdue"
    if age_days > _RECAP_DUE_DAYS:
        return "due"
    return "fresh"


def _recap_dir(team_os_dir: Path) -> Optional[Path]:
    """The ``_recap`` skill folder, from the highest-precedence root that has one."""
    candidates = (root / "_recap" for root in skills_dirs_for(team_os_dir))
    return next((d for d in candidates if d.is_dir()), None)


# ------------------------------------------------------------- path jail


def resolve_within(root: Path, rel: str) -> Optional[Path]:
    """Resolve ``rel`` under ``root``, or ``None`` if it escapes the root.

    The whole security story for the file-content endpoint: reject any
    absolute path, drive-letter, or ``..`` traversal that would resolve
    outside ``root``. Returns the resolved, existing file path on success.
    """
    if not rel:
        return None
    try:
        root_resolved = root.resolve()
        candidate = (root_resolved / rel).resolve()
    except (OSError, ValueError):
        return None
    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        return None
    return candidate


# --------------------------------------------------------------- helpers


def _skill_to_api(skill: Skill, team_os_root: Path) -> Dict[str, Any]:
    """API shape for one skill tile."""
    skill_md = skill.skill_dir / "SKILL.md"
    skill_md_rel = None
    if skill_md.is_file():
        try:
            skill_md_rel = str(skill_md.resolve().relative_to(team_os_root))
        except (OSError, ValueError):
            skill_md_rel = None
    return {
        "id": skill.id,
        "name": skill.name,
        "command": skill.command,
        "description": skill.description,
        "skill_md": skill_md_rel,
    }


def _resolve_skill(cfg: WebappConfig, skill_id: str) -> Skill:
    """Find a skill by folder id from the live scan, or 404.

    The launch slash-command is re-derived here from the validated scan
    (``skill.command``) — never taken from the URL — so a crafted path
    param can't reach the command line.
    """
    team_os_dir = Path(cfg.team_os_dir)
    skill = next(
        (s for s in scan_skills(team_os_dir) if s.id == skill_id), None
    )
    if skill is None:
        raise HTTPException(status_code=404, detail=f"unknown skill: {skill_id}")
    return skill


async def _spawn_skill_session(
    cfg: WebappConfig,
    request: Request,
    team_os_dir: Path,
    *,
    flags: str,
    name: str,
    kind: str,
    model: str,
    resume: bool,
    audit_skill: str,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    """Spawn a copilot session in team-os, audit it, mirror to PC, shape the reply.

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
        team_os_dir,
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
        sid=sid, agent="copilot", name=name, project=str(team_os_dir),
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


@router.get("/api/team-os/skills")
async def list_skills(request: Request) -> Dict[str, Any]:
    """List the team-os skills, live and alphabetical (public, token-gated).

    ``available`` is ``False`` when no skills dir exists (team-os
    not checked out, or ``team_os_dir`` mis-set) — the tab then shows
    disabled, the same way the Coding tab handles a missing projects_dir.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    team_os_dir = Path(cfg.team_os_dir)
    available = bool(skills_dirs_for(team_os_dir))
    try:
        team_os_root = team_os_dir.resolve()
    except (OSError, ValueError):
        team_os_root = team_os_dir
    skills = [
        _skill_to_api(s, team_os_root) for s in scan_skills(team_os_dir)
    ] if available else []
    return {
        "skills": skills,
        "team_os_dir": cfg.team_os_dir,
        "available": available,
    }


@router.get("/api/team-os/recap-status")
async def recap_status(request: Request) -> Dict[str, Any]:
    """Weekly-recap staleness for the Team OS tab tile (public, token-gated).

    Reports how long since the recap ledger was last written (the user's most
    recent promotion in review) as a badge ``staleness`` state, plus whether a
    headless draft is pending review. Read-only: one ``stat`` of the ledger + a
    glob of the proposals dir, both inside ``team_os_dir`` — no new file-read
    surface. ``available`` is ``False`` when team-os isn't checked out, so the
    tile hides, exactly like the skills list.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    team_os_dir = Path(cfg.team_os_dir)
    available = bool(skills_dirs_for(team_os_dir))
    recap_dir = _recap_dir(team_os_dir)

    age_days: Optional[float] = None
    ledger_exists = False
    try:
        ledger = recap_dir / _RECAP_LEDGER_REL if recap_dir else None
        if ledger and ledger.is_file():
            ledger_exists = True
            age_days = max(0.0, (time.time() - ledger.stat().st_mtime) / 86400.0)
    except OSError:
        pass

    proposal_name: Optional[str] = None
    try:
        pdir = recap_dir / _RECAP_PROPOSALS_REL if recap_dir else None
        if pdir and pdir.is_dir():
            names = _proposals_cache.get(
                pdir, "*.md", lambda: sorted((p.name for p in pdir.glob("*.md")), reverse=True)
            )
            proposal_name = names[0] if names else None
    except OSError:
        pass

    return {
        "available": available,
        "ledger_exists": ledger_exists,
        "age_days": None if age_days is None else round(age_days, 1),
        "staleness": _recap_staleness(age_days),
        "proposal_pending": proposal_name is not None,
        "proposal_name": proposal_name,
    }


@router.post("/api/team-os/recap/launch")
async def launch_recap(request: Request) -> Dict[str, Any]:
    """Launch a copilot session that invokes ``/weekly-recap`` (review) in team-os.

    The Weekly-recap tile's 🚀 — the interactive **review** half of the recap.
    Body: ``{"mode": "pty"|"remote", "model": str}``
    (``model`` ∈ "" (Default) + ``copilot_models``). The drafting half runs
    headless on a schedule (the recap-draft Job), so this tile is review-only:
    no ``/weekly-recap draft`` and no resume. cwd is fixed to ``team_os_dir``;
    the first prompt (``-i``) is a bare ``/weekly-recap``.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    team_os_dir = Path(cfg.team_os_dir)
    if not team_os_dir.is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"team_os_dir does not exist: {cfg.team_os_dir}",
        )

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
        cfg, request, team_os_dir,
        flags=flags, name=_RECAP_COMMAND, kind=kind, model=model, resume=False,
        audit_skill="_recap", body=body,
    )
    return {"launched": _RECAP_COMMAND, **result}


@router.post("/api/team-os/skills/{skill_id}/launch")
async def launch_skill(skill_id: str, request: Request) -> Dict[str, Any]:
    """Launch a copilot session that auto-invokes ``/<skill>`` in team-os.

    Body: ``{"mode": "pty"|"remote", "model": str, "resume": bool}`` (``model``
    ∈ "" (Default) + ``copilot_models``). The cwd is fixed to ``team_os_dir``;
    the model comes from the tab's combo; the first prompt (``-i``) is a bare
    ``/<skill>`` (no free text — Copilot supports ``/skill`` invocation).
    Mirrors the Coding tab's coding launch (PTY streamed to the phone
    vs. detached console window, + PC mirror window + audit).

    Resume reopens Copilot's own native session picker instead
    of invoking the skill: it **drops the ``/<skill>`` prompt** and launches
    via the shared resume path (``build_resume_flags`` → ``--resume`` with no
    id, the same shape the Coding tab's ``apps.py`` uses). Resume is
    orthogonal to Detached (matching the Coding tab): the
    requested ``mode`` still decides where the picker renders — a detached
    console window (``mode="remote"``) or a streamed PTY (``mode="pty"``).
    """
    cfg: WebappConfig = request.app.state.webapp_config
    team_os_dir = Path(cfg.team_os_dir)
    if not team_os_dir.is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"team_os_dir does not exist: {cfg.team_os_dir}",
        )
    skill = _resolve_skill(cfg, skill_id)

    body = await maybe_json(request)
    mode = str(body.get("mode") or "pty").strip().lower()
    model = _resolve_launch_model(cfg, body)
    resume = bool(body.get("resume", False))

    # Model override is per-launch (the tab's model combo); the rest of the
    # flags (autopilot / context / effort / allow-all) come from the shared
    # Coding options. The bare /<skill> is appended as copilot's ``-i``
    # first prompt — skill.command is a validated slug, so no shell-quoting is
    # needed. On Resume we drop the /<skill> prompt and launch through the
    # agent's native resume path instead: `copilot --resume` with no session
    # id opens Copilot's own session picker over the PTY.
    if resume:
        flags = build_resume_flags(cfg, "copilot", model_override=model)
    else:
        flags = " ".join(
            p for p in (
                build_copilot_flags(cfg, model_override=model),
                copilot_prompt_flag(f"/{skill.command}"),
            ) if p
        )
    name = skill.name

    # Detached and Resume are orthogonal (matching the Coding
    # tab): the requested mode decides where the session renders — a detached
    # console (remote) or a streamed PTY — independent of resume.
    kind = "remote" if mode == "remote" else "pty"
    result = await _spawn_skill_session(
        cfg, request, team_os_dir,
        flags=flags, name=name, kind=kind, model=model, resume=resume,
        audit_skill=skill.id, body=body,
    )
    return {"launched": skill.id, **result}


@router.get("/api/team-os/skills/{skill_id}/files")
async def list_skill_files(skill_id: str, request: Request) -> Dict[str, Any]:
    """File tree for a skill's content (private network + passkey, gated upstream).

    Returns the skill's own files (public ``SKILL.md`` / ``description.md``
    / ``maintenance.md`` and the private ``context`` / ``memory`` /
    ``examples`` / ``conversations`` subtrees) plus the shared
    ``identity/``. Each entry's ``path`` is relative to ``team_os_dir`` —
    the only thing the file-content endpoint accepts.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    team_os_dir = Path(cfg.team_os_dir)
    try:
        team_os_root = team_os_dir.resolve()
    except (OSError, ValueError):
        raise HTTPException(status_code=400, detail="team_os_dir invalid")
    skill = _resolve_skill(cfg, skill_id)

    files: List[Dict[str, str]] = []
    files.extend(walk_files(skill.skill_dir, team_os_root, category=None))
    files.extend(
        walk_files(team_os_dir / "identity", team_os_root, category="identity")
    )
    return {
        "skill": _skill_to_api(skill, team_os_root),
        "files": files,
    }


@router.get("/api/team-os/file")
async def get_file(request: Request) -> Dict[str, Any]:
    """Return a single file's text content (private network + passkey, path-jailed).

    ``path`` is relative to ``team_os_dir``; anything escaping that root
    (absolute paths, ``..`` traversal) is rejected — the jail is the whole
    security story here. Non-text / oversized files are refused.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    rel = request.query_params.get("path", "")
    resolved = resolve_within(Path(cfg.team_os_dir), rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes team_os_dir")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if resolved.suffix.lower() not in _TEXT_SUFFIXES:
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
    ``team_os_dir`` first, then required to live under
    ``<skills root>/<skill>/conversations/``. Used by the browser's
    edit-mode 🗑️ to declutter trial-run logs.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    rel = request.query_params.get("path", "")
    resolved = resolve_within(Path(cfg.team_os_dir), rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes team_os_dir")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if not _is_conversation_file(Path(cfg.team_os_dir), resolved):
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


# Date-stamped prefix (YYYY-MM-DD-HHMM-) a rename preserves — only the slug
# after it changes (mirrors fleet-config's conversation_capture.py naming).
_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}-\d{4}-)")


def _sanitize_slug(raw: str) -> str:
    """Lower-case, collapse non-alphanumeric runs to single dashes, trim.

    Server-side mirror of the client slugify — the real guard: even a
    crafted ``slug`` can only ever become ``[a-z0-9-]`` chars, so it can't
    carry a path separator or ``..`` into the new filename.
    """
    return re.sub(r"[^a-z0-9]+", "-", str(raw).strip().lower()).strip("-")


def _renamed(old_name: str, slug: str) -> str:
    """New filename: keep the date prefix + extension, swap in ``slug``."""
    stem = Path(old_name).stem
    ext = Path(old_name).suffix
    match = _DATE_PREFIX_RE.match(stem)
    prefix = match.group(1) if match else ""
    return f"{prefix}{slug}{ext}"


def _rel_to_root(team_os_dir: Path, path: Path) -> str:
    """Path relative to ``team_os_dir`` (the shape the file endpoints use)."""
    try:
        return str(path.resolve().relative_to(team_os_dir.resolve()))
    except (OSError, ValueError):
        return path.name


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
    slug = _sanitize_slug(body.get("slug") or "")

    resolved = resolve_within(Path(cfg.team_os_dir), rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes team_os_dir")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if not _is_conversation_file(Path(cfg.team_os_dir), resolved):
        raise HTTPException(
            status_code=403, detail="only conversation logs can be renamed"
        )
    if not slug:
        raise HTTPException(status_code=400, detail="name cannot be empty")

    target = resolved.with_name(_renamed(resolved.name, slug))
    new_rel = _rel_to_root(Path(cfg.team_os_dir), target)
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
    await audit_off_loop(
        audit.audit_event,
        "teamos_rename", path=rel, to=new_rel, client=client_ip(request)
    )
    return {"renamed": rel, "to": new_rel, "name": target.name}


def _is_conversation_file(team_os_dir: Path, resolved: Path) -> bool:
    """True only for a real log under ``<skills root>/<skill>/conversations/``.

    The delete/rename guard — anything else (source files, other private
    dirs, files outside any skill) is rejected. The ``.gitkeep`` placeholder
    that keeps an empty ``conversations/`` tracked in git is explicitly
    excluded: deleting or renaming it would untrack the directory.
    """
    if resolved.name == ".gitkeep":
        return False
    for skills_root in skills_dirs_for(team_os_dir):
        try:
            parts = resolved.relative_to(skills_root.resolve()).parts
        except (OSError, ValueError):
            continue
        # parts == (<skill>, "conversations", <file…>)
        if len(parts) >= 3 and parts[1] == "conversations":
            return True
    return False


# --------------------------------------------------------------- walk


_walk_cache = DirListingCache()


def walk_files(
    root: Path, team_os_root: Path, category: Optional[str]
) -> List[Dict[str, str]]:
    """The tree listing of :func:`_walk_files`, kept while no folder in it changed.

    A listing only changes when an entry is added, removed or renamed, which
    moves its folder's mtime, so an unchanged tree costs one ``stat`` per
    folder instead of a walk. Each call gets its own copy of the rows.
    """
    rows = _walk_cache.get(
        root,
        (str(team_os_root), category),
        lambda: _walk_files(root, team_os_root, category),
        recursive=True,
        skip=_BROWSE_SKIP_DIRS,
    )
    return [dict(row) for row in rows]


def _walk_files(
    root: Path, team_os_root: Path, category: Optional[str]
) -> List[Dict[str, str]]:
    """List text files under ``root`` as ``{path, name, category}`` dicts.

    ``path`` is relative to ``team_os_root`` (what the file endpoint
    accepts); ``name`` is a readable row label; ``category`` is the
    caller's label, or — when ``None`` — the first path component under
    ``root`` (so a skill's ``memory/observations.md`` lands under category
    ``memory`` and a top-level ``SKILL.md`` under ``skill``). When the
    category is derived from that leading directory, ``name`` drops it —
    the section header already shows it, so repeating it in the row just
    wastes horizontal space. Sorted by category then path.
    """
    if not root.is_dir():
        return []
    out: List[Dict[str, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in _BROWSE_SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() not in _TEXT_SUFFIXES:
            continue
        try:
            rel_root = path.resolve().relative_to(team_os_root)
            rel_name = path.relative_to(root)
        except (OSError, ValueError):
            continue
        if category is not None:
            cat = category
            name = str(rel_name)
        else:
            parts = rel_name.parts
            if len(parts) > 1:
                # Leading dir becomes the category — drop it from the label
                # so the row doesn't echo its own section header.
                cat = parts[0]
                name = str(Path(*parts[1:]))
            else:
                cat = "skill"
                name = str(rel_name)
        out.append(
            {"path": str(rel_root), "name": name, "category": cat}
        )
    out.sort(key=lambda f: (f["category"], f["path"]))
    return out
