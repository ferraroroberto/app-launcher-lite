"""The Packages card's payload: each pin against the latest release and the update bot's open merge request.

A repo whose base is behind ``origin`` is read at ``origin``'s pin (:mod:`src.package_sync.origin`);
one already on the latest release there is ``stale``, not behind. Every fact that could not be established is ``unknown`` with its reason: a source that does
not answer never leaves a row "current", and a repo's merge request is "none" only when the
Board's GitLab cache is fresh and complete. A repo outside the GitLab group the Board reads is
``elsewhere``: its requests are not looked for.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.clients import gitlab
from src.package_sync import journal, provenance
from src.package_sync.live import installed_release
from src.package_sync.origin import listed_pin
from src.package_sync.pins import (
    PACKAGES,
    Package,
    SourceError,
    released_versions,
    version,
)
from src.package_sync.repos import PinnedRepo, pinned_repos
from src.scanner import origin_url, scan_project_dirs
from src.team_mirror import forge

logger = logging.getLogger(__name__)

#: How long a source's release list is reused; a manual refresh reads it again.
VERSIONS_TTL_S = 10 * 60
#: Past this age the GitLab cache no longer proves that a repo has no open merge request.
MR_CACHE_MAX_AGE_S = 15 * 60

_versions_cache: Dict[Tuple[str, str], Tuple[float, List[str], str]] = {}


def rows(projects_dir: str, ignore: Sequence[str]) -> List[PinnedRepo]:
    """The pinning repos among the Projects card's folders.

    A linked worktree (``.git`` is a file there) is another checkout of a repo already
    listed, on a branch of its own, so it is left out.
    """
    projects = scan_project_dirs(Path(projects_dir), list(ignore))
    return pinned_repos([p for p in projects if (p.project_dir / ".git").is_dir()])


def _versions(package: Package, source: str, cwd: Path, refresh: bool) -> Tuple[List[str], str]:
    key = (package.name, source)
    hit = _versions_cache.get(key)
    if hit and not refresh and time.monotonic() - hit[0] < VERSIONS_TTL_S:
        return hit[1], hit[2]
    try:
        found, error = released_versions(package, source, cwd), ""
        if not found:
            error = "the package source lists no release"
    except SourceError as exc:
        found, error = [], str(exc)
        logger.warning("⚠️ packages: %s releases unreadable (%s)", package.name, exc)
    _versions_cache[key] = (time.monotonic(), found, error)
    return found, error


def clear_versions() -> None:
    """Forget the cached release lists, so the next read asks each source again."""
    _versions_cache.clear()


def forge_of(row: PinnedRepo, gitlab_host: str) -> str:
    """The forge of the repo's own ``origin``, as the Projects card groups it."""
    return forge.source_of(origin_url(row.path), gitlab_host)


def managed(pinned: Sequence[PinnedRepo], gitlab_host: str) -> List[PinnedRepo]:
    """The rows whose packages this install moves: the GitLab repos'.

    A repo from any other source gets its packages by being pulled, so a move made here
    would double that work.
    """
    return [row for row in pinned if forge_of(row, gitlab_host) == forge.GITLAB]


def state_of(pinned: str, latest: Optional[str]) -> Tuple[str, str]:
    """``(state, part)``: ``behind`` with its highest differing part, ``current`` or ``unknown``.

    A pin newer than every listed release is ``unknown``: the list does not account for it.
    """
    if latest is None:
        return "unknown", ""
    old, new = version(pinned), version(latest)
    if old == new:
        return "current", ""
    if old > new:
        return "unknown", ""
    return "behind", "major" if old[0] != new[0] else "minor" if old[1] != new[1] else "patch"


def _cache_gap(cache: Dict[str, Any]) -> str:
    """Why the cached merge requests cannot prove that one does not exist; empty when they can."""
    stamp = cache.get("fetched_at")
    if cache.get("error"):
        return "the last GitLab read failed"
    if not stamp:
        return "GitLab has not been read yet"
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return "the GitLab read has no readable time"
    if age.total_seconds() > MR_CACHE_MAX_AGE_S:
        return "the last GitLab read is old"
    if len(cache.get("prs") or []) >= gitlab._PAGE:
        return "GitLab returned a full page of merge requests, so some may be missing"
    return ""


def bump_mr(row: PinnedRepo, cache: Dict[str, Any], group: str, gitlab_host: str) -> Dict[str, Any]:
    """The update bot's open merge request for ``row``: ``open``, ``none``, ``elsewhere``, or ``unknown`` with ``why``.

    One to a version the repo already pins, or is past, is superseded and does not count.
    """
    origin, group = origin_url(row.path), group.strip("/")
    if not origin or not group or forge.source_of(origin, gitlab_host) != forge.GITLAB:
        return {"state": "elsewhere"}
    project = forge.remote_of(origin).path.lower()
    if not project.startswith(group.lower() + "/"):
        return {"state": "elsewhere"}
    branch = re.compile(re.escape(row.package.bot_branch_prefix) + r"(\d+\.\d+\.\d+)")
    found = []
    for mr in cache.get("prs") or []:
        match = branch.fullmatch(str(mr.get("source_branch") or ""))
        if match and f"/{project}/-/" in str(mr.get("url") or "").lower() and version(match[1]) > version(row.pinned):
            found.append((version(match[1]), match[1], mr))
    if found:
        _, to, mr = max(found, key=lambda f: f[0])
        return {"state": "open", "number": mr.get("number"), "url": mr.get("url"), "to": to}
    gap = _cache_gap(cache)
    return {"state": "unknown", "why": gap} if gap else {"state": "none"}


def listing(
    pinned: Sequence[PinnedRepo], cwd: Path, cache: Dict[str, Any], group: str, gitlab_host: str, refresh: bool,
) -> Dict[str, Any]:
    """``{packages: [{name, latest, error, repos, host}], repos: [...], mrs_read_at}``; a row's ``forge`` says
    whether it is :func:`managed`, its ``source`` where its package comes from (:mod:`src.package_sync.provenance`).

    Every known package has a line, one no project here pins included (``repos`` 0, its source
    not read): left out, a computer with older checkouts would seem not to know the package.
    """
    packages: Dict[Tuple[str, str], Dict[str, Any]] = {}
    repos = []
    entries = journal.read()
    for row in pinned:
        found, error = _versions(row.package, row.source, cwd, refresh)
        latest = found[-1] if found else None
        line = packages.setdefault((row.package.name, row.source),
                                   {"name": row.package.name, "latest": latest, "error": error or None, "repos": 0,
                                    "host": provenance.source_host(row.source, gitlab_host)})
        line["repos"] += 1
        pin, local_pin = listed_pin(row)
        row = replace(row, pinned=pin)
        state, part = state_of(pin, latest)
        if local_pin and state == "current":
            state = "stale"  # nothing to move: only this checkout is behind
        owner = forge_of(row, gitlab_host)
        installed, _, unread = installed_release(row)
        repos.append({
            "id": row.id, "name": row.name, "package": row.package.name, "pinned": row.pinned,
            "local_pinned": local_pin, "latest": latest, "state": state, "part": part, "forge": owner,
            "source": provenance.source_for(owner), "source_note": provenance.source_note(owner, row.spec, gitlab_host),
            # Origin's pin may sit on another line of its own copy of the file.
            "pin_file": row.settings.requirements, "pin_line": 0 if local_pin else row.line,
            "installed": installed, "installed_why": unread,
            "settings_error": row.settings.error or None,
            "mr": bump_mr(row, cache, group, gitlab_host), "source_error": error or None,
            "revert_to": journal.revert_target(entries, row.id, row.package.name, row.pinned),
        })
    used = {name for name, _ in packages}
    lines = list(packages.values()) + [{"name": p.name, "latest": None, "error": None, "repos": 0}
                                       for p in PACKAGES if p.name not in used]
    return {"packages": sorted(lines, key=lambda p: p["name"]), "repos": repos, "mrs_read_at": cache.get("fetched_at")}
