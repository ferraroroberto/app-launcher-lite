"""One project's merge requests, read and closed live through ``glab``.

:mod:`src.clients.gitlab` holds the cached group-wide reads; these calls ask GitLab now, because
package sync closes a merge request on what they answer. ``project`` is the full
``group/sub/project`` path. Each raises :class:`~src.clients.glab_cli.GlabError` when GitLab did
not answer or refused.
"""

from __future__ import annotations

from typing import Any, Dict, List
from urllib.parse import quote

from src.clients import gitlab, glab_cli
from src.clients.glab_cli import GlabError

_TIMEOUT_S = 60.0
_PAGE = 100


def _at(project: str) -> str:
    return f"projects/{quote(project, safe='')}"


def open_mrs(project: str, host: str) -> List[Dict[str, Any]]:
    """Every open merge request of one project as GitLab gives it; a full page is an error, as some may be missing."""
    data = gitlab._api_json(f"{_at(project)}/merge_requests?state=opened&per_page={_PAGE}", host)
    if not isinstance(data, list) or not all(isinstance(mr, dict) for mr in data):
        raise GlabError("glab merge request list printed no list")
    if len(data) >= _PAGE:
        raise GlabError(f"the project has {_PAGE} or more open merge requests, so some may be missing")
    return data


def same_project(mr: Dict[str, Any]) -> bool:
    """Whether the project itself sent the merge request; a fork's branch is someone else's."""
    return mr.get("source_project_id") is not None and mr.get("source_project_id") == mr.get("target_project_id")


def file_text(project: str, path: str, ref: str, host: str) -> str:
    """One file's text on ``ref`` as GitLab holds it now."""
    where = f"{_at(project)}/repository/files/{quote(path, safe='')}/raw?ref={quote(ref, safe='')}"
    return glab_cli.run(["api", where], host=host, timeout=_TIMEOUT_S)


def close_mr(project: str, number: int, host: str) -> None:
    """Close a merge request; :func:`mr_state` is what confirms it."""
    gitlab._send("PUT", f"{_at(project)}/merge_requests/{int(number)}", {"state_event": "close"}, host)


def comment_mr(project: str, number: int, body: str, host: str) -> None:
    gitlab._send("POST", f"{_at(project)}/merge_requests/{int(number)}/notes", {"body": body}, host)


def mr_state(project: str, number: int, host: str) -> str:
    """``opened``, ``closed``, ``locked`` or ``merged``; :class:`GlabError` when unread."""
    data = gitlab._api_json(f"{_at(project)}/merge_requests/{int(number)}", host)
    state = data.get("state") if isinstance(data, dict) else None
    if not isinstance(state, str) or not state:
        raise GlabError("glab merge request read printed no state")
    return state


def delete_branch(project: str, branch: str, host: str) -> None:
    """Delete one branch on GitLab by its exact name."""
    glab_cli.run(["api", f"{_at(project)}/repository/branches/{quote(branch, safe='')}", "--method", "DELETE"],
                 host=host, timeout=_TIMEOUT_S)
