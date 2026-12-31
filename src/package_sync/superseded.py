"""Close the merge requests a move has made pointless: the update bot's old ones, and a waiting move cut again.

A bot merge request is superseded when the version it moves to is at or below the pin on the
repo's base branch **on its forge**: a local pin that was never pushed closes nothing. A repo whose
``origin`` is on GitHub has pull requests in their place, under the same rules. Only the
bot's own branch (``<slug>-bump/v<X.Y.Z>`` in the same project, aimed at that base) is touched. Each
one is closed, read back, given a "superseded by vX.Y.Z" comment and then loses its branch by a plain
delete. Anything that could not be confirmed is ``unknown`` with its reason, never ``closed``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Dict, List

from src.clients import github_prs, gitlab_mrs
from src.clients.gh_cli import GhError
from src.clients.glab_cli import GlabError
from src.package_sync.pins import pinned, version
from src.package_sync.repos import PinnedRepo
from src.safe_files.safe_redact import redact
from src.scanner import git_status, origin_url
from src.team_mirror import forge

logger = logging.getLogger(__name__)

CLOSED, UNKNOWN = "closed", "unknown"


def _unknown(note: str, number: Any = None) -> Dict[str, Any]:
    return {"number": number, "state": UNKNOWN, "note": note}


@dataclass(frozen=True)
class _Host:
    """The forge a repo lives on: its calls, and how the card names one of its requests."""

    api: ModuleType
    name: str
    what: str
    mark: str


_GITLAB = _Host(gitlab_mrs, "GitLab", "merge request", "!")
_GITHUB = _Host(github_prs, "GitHub", "pull request", "PR #")
_ERRORS = (GlabError, GhError)


def _close(on: _Host, remote: forge.Remote, number: int, branch: str, why: str) -> Dict[str, Any]:
    """Close one request, confirm it, say ``why`` on it and delete its branch."""
    project, host, it = remote.path, remote.host, f"{on.mark}{number}"
    try:
        on.api.close_mr(project, number, host)
        state = on.api.mr_state(project, number, host)
    except _ERRORS as exc:
        return _unknown(f"{it} is {why}, but closing it is not confirmed ({exc})", number)
    if state != "closed":
        return _unknown(f"{it} is {why}, but {on.name} reads it as {state}", number)
    note = f"closed {it}, {why}"
    try:
        on.api.comment_mr(project, number, why, host)
    except _ERRORS as exc:
        note += f"; the comment saying so was not posted ({exc})"
    try:
        on.api.delete_branch(project, branch, host)
    except _ERRORS as exc:
        note += f"; its branch {branch} was not deleted ({exc})"
    return {"number": number, "state": CLOSED, "note": note}


def close_superseded(row: PinnedRepo, group: str, gitlab_host: str = "") -> List[Dict[str, Any]]:
    """``[{number, state, note}]`` for each superseded bot request of ``row``; empty when there is none.

    On GitLab only projects under ``group`` are looked at, the ones the Board reads GitLab for. On
    GitHub it is the repo's own ``origin``, which the run already pushes a passing move to.
    """
    origin, group = origin_url(row.path), group.strip("/")
    if not origin:
        return []
    kind = forge.source_of(origin, gitlab_host)
    if kind not in (forge.GITLAB, forge.GITHUB):
        return []
    on, remote = _GITHUB if kind == forge.GITHUB else _GITLAB, forge.remote_of(origin)
    if on is _GITLAB and not (group and remote.path.lower().startswith(group.lower() + "/")):
        return []
    base = row.settings.base or git_status(row.path).default_branch or "main"
    bot_branch = re.compile(re.escape(row.package.bot_branch_prefix) + r"(\d+\.\d+\.\d+)")
    try:
        found = []
        for mr in on.api.open_mrs(remote.path, remote.host):
            match = bot_branch.fullmatch(str(mr.get("source_branch") or ""))
            if match and on.api.same_project(mr) and mr.get("target_branch") == base:
                found.append((int(mr["iid"]), match[0], match[1]))
        if not found:
            return []
        pin = pinned(row.package, on.api.file_text(remote.path, row.settings.requirements, base, remote.host))
    except (*_ERRORS, KeyError, TypeError, ValueError) as exc:
        return [_unknown(f"whether the update bot has a superseded {on.what} is unknown ({exc})")]
    if pin is None:
        return [_unknown(f"whether the update bot's {on.what} is superseded is unknown "
                         f"(no pin line on {on.name}'s {base})")]
    out = [_close(on, remote, number, branch, f"superseded by v{pin}")
           for number, branch, to in found if version(to) <= version(pin)]
    for mr in out:
        logger.info("ℹ️ package sync: %s %s: %s", row.name, row.package.name, mr["note"])
    return out


def drop_waiting(remote: forge.Remote, branch: str) -> str:
    """Close the open merge request of an earlier move's ``branch`` and delete the branch, so it can be pushed anew.

    Empty when the branch is gone; else why it is not.
    """
    try:
        numbers = [int(mr["iid"]) for mr in gitlab_mrs.open_mrs(remote.path, remote.host)
                   if mr.get("source_branch") == branch and gitlab_mrs.same_project(mr)]
        for number in numbers:
            gitlab_mrs.close_mr(remote.path, number, remote.host)
            state = gitlab_mrs.mr_state(remote.path, number, remote.host)
            if state != "closed":
                return f"GitLab reads the earlier !{number} as {state}"
        gitlab_mrs.delete_branch(remote.path, branch, remote.host)
    except (GlabError, KeyError, TypeError, ValueError) as exc:
        return redact(exc)
    for number in numbers:
        try:
            gitlab_mrs.comment_mr(remote.path, number, "replaced by a new move to the same version", remote.host)
        except GlabError as exc:  # the branch is gone, so the new move goes on without the comment
            logger.warning("⚠️ package sync: !%s was closed without a comment (%s)", number, exc)
    return ""
