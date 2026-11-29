"""Whether a repo is a project of the launcher's `gitlab_group`, for the plan writer.

The Board shows only that group's work, so a plan row for any other repo could
never be shown or loaded. The answer is read live through `glab`, and a read that
cannot say is `None`, never "outside".
"""

from __future__ import annotations

import json
import subprocess
import urllib.parse
from typing import Optional, Tuple

import gitlab_namespace

from chief import launcher

_PAGE = 100
# GitLab matches a shorter `search` term exactly or not at all by field, so a
# short name is looked for in the plain list instead.
_MIN_SEARCH = 3


def membership(repo: str) -> Tuple[Optional[bool], str]:
    """`(True, group)`, `(False, group)`, or `(None, why)` when it is not established."""
    group, why = gitlab_namespace.from_config()
    if group is None:
        return None, why
    host = gitlab_namespace.resolve_host()
    query = f"include_subgroups=true&archived=false&per_page={_PAGE}"
    if len(repo) >= _MIN_SEARCH:
        query += f"&search={urllib.parse.quote(repo, safe='')}"
    try:
        res = launcher.run_glab(
            ["api", f"groups/{urllib.parse.quote(group, safe='')}/projects?{query}"], host=host)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"glab did not run ({type(exc).__name__})"
    if res.returncode != 0:
        said = (res.stderr.strip().splitlines() or ["glab error"])[-1]
        return None, said + gitlab_namespace.tried(host, group)
    try:
        rows = json.loads(res.stdout)
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        return None, "glab printed no project list"
    if any(str(row.get("path") or "").lower() == repo.lower() for row in rows if isinstance(row, dict)):
        return True, group
    if len(rows) >= _PAGE:
        return None, "the project list filled a page"
    return False, group
