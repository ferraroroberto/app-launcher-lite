"""Close the merge requests a move has made pointless: the update bot's old ones, and a waiting move cut again.

A bot merge request is superseded when the version it moves to is at or below the pin on the
repo's base branch **on GitLab**: a local pin that was never pushed closes nothing. Only the bot's
own branch (``<slug>-bump/v<X.Y.Z>`` in the same project, aimed at that base) is touched. Each one
is closed, read back, given a "superseded by vX.Y.Z" comment and then loses its branch by a plain
delete. Anything that could not be confirmed is ``unknown`` with its reason, never ``closed``.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

from src.clients import gitlab_mrs
from src.clients.glab_cli import GlabError
from src.package_sync.pins import pinned, version
from src.package_sync.repos import PinnedRepo
from src.scanner import git_status, origin_url
from src.team_mirror import forge

logger = logging.getLogger(__name__)

CLOSED, UNKNOWN = "closed", "unknown"


def _unknown(note: str, number: Any = None) -> Dict[str, Any]:
    return {"number": number, "state": UNKNOWN, "note": note}


def _close(remote: forge.Remote, number: int, branch: str, why: str) -> Dict[str, Any]:
    """Close one merge request, confirm it, say ``why`` on it and delete its branch."""
    project, host = remote.path, remote.host
    try:
        gitlab_mrs.close_mr(project, number, host)
        state = gitlab_mrs.mr_state(project, number, host)
    except GlabError as exc:
        return _unknown(f"!{number} is {why}, but closing it is not confirmed ({exc})", number)
    if state != "closed":
        return _unknown(f"!{number} is {why}, but GitLab reads it as {state}", number)
    note = f"closed !{number}, {why}"
    try:
        gitlab_mrs.comment_mr(project, number, why, host)
    except GlabError as exc:
        note += f"; the comment saying so was not posted ({exc})"
    try:
        gitlab_mrs.delete_branch(project, branch, host)
    except GlabError as exc:
        note += f"; its branch {branch} was not deleted ({exc})"
    return {"number": number, "state": CLOSED, "note": note}


def _same_project(mr: Dict[str, Any]) -> bool:
    """Whether the project itself sent the merge request; a fork's branch is someone else's."""
    return mr.get("source_project_id") is not None and mr.get("source_project_id") == mr.get("target_project_id")


def close_superseded(row: PinnedRepo, group: str, gitlab_host: str = "") -> List[Dict[str, Any]]:
    """``[{number, state, note}]`` for each superseded bot merge request of ``row``; empty when there is none.

    Only projects under ``group`` are looked at, the ones the Board reads GitLab for.
    """
    origin, group = origin_url(row.path), group.strip("/")
    if not origin or not group or forge.source_of(origin, gitlab_host) != forge.GITLAB:
        return []
    remote = forge.remote_of(origin)
    if not remote.path.lower().startswith(group.lower() + "/"):
        return []
    base = row.settings.base or git_status(row.path).default_branch or "main"
    bot_branch = re.compile(re.escape(row.package.bot_branch_prefix) + r"(\d+\.\d+\.\d+)")
    try:
        found = []
        for mr in gitlab_mrs.open_mrs(remote.path, remote.host):
            match = bot_branch.fullmatch(str(mr.get("source_branch") or ""))
            if match and _same_project(mr) and mr.get("target_branch") == base:
                found.append((int(mr["iid"]), match[0], match[1]))
        if not found:
            return []
        pin = pinned(row.package, gitlab_mrs.file_text(remote.path, row.settings.requirements, base, remote.host))
    except (GlabError, KeyError, TypeError, ValueError) as exc:
        return [_unknown(f"whether the update bot has a superseded merge request is unknown ({exc})")]
    if pin is None:
        return [_unknown("whether the update bot's merge request is superseded is unknown "
                         f"(no pin line on GitLab's {base})")]
    out = [_close(remote, number, branch, f"superseded by v{pin}")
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
                   if mr.get("source_branch") == branch and _same_project(mr)]
        for number in numbers:
            gitlab_mrs.close_mr(remote.path, number, remote.host)
            state = gitlab_mrs.mr_state(remote.path, number, remote.host)
            if state != "closed":
                return f"GitLab reads the earlier !{number} as {state}"
        gitlab_mrs.delete_branch(remote.path, branch, remote.host)
    except (GlabError, KeyError, TypeError, ValueError) as exc:
        return str(exc)
    for number in numbers:
        try:
            gitlab_mrs.comment_mr(remote.path, number, "replaced by a new move to the same version", remote.host)
        except GlabError as exc:  # the branch is gone, so the new move goes on without the comment
            logger.warning("⚠️ package sync: !%s was closed without a comment (%s)", number, exc)
    return ""
