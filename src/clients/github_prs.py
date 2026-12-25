"""One GitHub repo's pull requests, read and closed live through ``gh``.

The same calls as :mod:`src.clients.gitlab_mrs`, row keys included, so package sync closes a
superseded bot request on either host with one set of rules. Each raises
:class:`~src.clients.gh_cli.GhError` when GitHub did not answer or refused.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List
from urllib.parse import quote

from src.clients import gh_cli
from src.clients.gh_cli import GhError

_TIMEOUT_S = 60.0
_PAGE = 100


def _json(args: List[str]) -> Any:
    out = gh_cli.run(args, timeout=_TIMEOUT_S)
    try:
        return json.loads(out)
    except ValueError as exc:
        raise GhError(f"gh returned unparseable JSON: {exc}") from exc


def open_mrs(project: str, host: str = "") -> List[Dict[str, Any]]:
    """Every open pull request of one repo; a full page is an error, as some may be missing."""
    data = _json(["pr", "list", "--repo", project, "--state", "open", "--limit", str(_PAGE),
                  "--json", "number,headRefName,baseRefName,isCrossRepository"])
    if not isinstance(data, list) or not all(isinstance(pr, dict) for pr in data):
        raise GhError("gh pr list printed no list")
    if len(data) >= _PAGE:
        raise GhError(f"the repo has {_PAGE} or more open pull requests, so some may be missing")
    return [{"iid": pr.get("number"), "source_branch": pr.get("headRefName"),
             "target_branch": pr.get("baseRefName"), "cross": pr.get("isCrossRepository")} for pr in data]


def same_project(pr: Dict[str, Any]) -> bool:
    """Whether the repo itself sent the pull request; a fork's branch is someone else's."""
    return pr.get("cross") is False


def file_text(project: str, path: str, ref: str, host: str = "") -> str:
    """One file's text on ``ref`` as GitHub holds it now."""
    where = f"repos/{project}/contents/{quote(path)}?ref={quote(ref, safe='')}"
    return gh_cli.run(["api", "-H", "Accept: application/vnd.github.raw+json", where], timeout=_TIMEOUT_S)


def close_mr(project: str, number: int, host: str = "") -> None:
    """Close a pull request; :func:`mr_state` is what confirms it."""
    gh_cli.run(["pr", "close", str(int(number)), "--repo", project], timeout=_TIMEOUT_S)


def comment_mr(project: str, number: int, body: str, host: str = "") -> None:
    gh_cli.run(["pr", "comment", str(int(number)), "--repo", project, "--body", body], timeout=_TIMEOUT_S)


def mr_state(project: str, number: int, host: str = "") -> str:
    """``open``, ``closed`` or ``merged``; :class:`GhError` when unread."""
    data = _json(["pr", "view", str(int(number)), "--repo", project, "--json", "state"])
    state = data.get("state") if isinstance(data, dict) else None
    if not isinstance(state, str) or not state:
        raise GhError("gh pr view printed no state")
    return state.lower()


def delete_branch(project: str, branch: str, host: str = "") -> None:
    """Delete one branch on GitHub by its exact name."""
    gh_cli.run(["api", "-X", "DELETE", f"repos/{project}/git/refs/heads/{quote(branch)}"], timeout=_TIMEOUT_S)
