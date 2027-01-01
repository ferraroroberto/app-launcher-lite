"""What Settings offers for the second git host: the checkout to use, its remotes and glab's sign-in.

Read only. The sign-in check is ``glab auth status`` on glab's own login or this process's
environment, as the publisher runs it: no saved token is read, and only the state goes out.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.clients import glab_cli, glab_signin
from src.git_utils import run_git
from src.package_sync.listing import rows
from src.package_sync.second_host_publish import PUBLISHER
from src.scanner import scan_project_dirs
from src.team_mirror import forge
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

LOGGED_IN, NOT_LOGGED_IN, NOT_INSTALLED, UNKNOWN = "logged-in", "not-logged-in", "not-installed", "unknown"

# glab's own words for "no usable sign-in", read live from glab 1.131; any other failure
# (a network error, say) leaves the sign-in unknown.
_NOT_SIGNED_IN = ("has not been authenticated", "401 unauthorized")


def suggest_checkout(cfg: WebappConfig) -> str:
    """The one checkout on this computer that can publish the releases; empty when none or several.

    Looked for among the project folders and the local folders the listed pins name as their source.
    """
    folders = [p.project_dir for p in scan_project_dirs(Path(cfg.projects_dir), list(cfg.projects_ignore))]
    folders += [Path(row.settings.source) for row in rows(cfg.projects_dir, cfg.projects_ignore)
                if row.settings.source]
    found = {f.resolve() for f in folders
             if f.is_absolute() and (f / ".git").is_dir() and (f / PUBLISHER).is_file()}
    return str(found.pop()) if len(found) == 1 else ""


def remotes_of(checkout: str) -> Optional[List[str]]:
    """The checkout's git remotes; None when they could not be read."""
    path = Path(checkout)
    if not checkout or not (path / ".git").exists():
        return None
    out = run_git(path, ["remote"])
    return None if out is None else out.split()


def _remote_host(checkout: str, remote: str) -> Optional[str]:
    """The web host of ``remote``; None when it cannot be read or names no host."""
    url = run_git(Path(checkout), ["remote", "get-url", remote])
    return (forge.remote_of(url).host or None) if url else None


def glab_state(host: str) -> str:
    """Whether glab is signed in to ``host``."""
    env = {**os.environ, "GITLAB_HOST": host}
    try:
        code, text = glab_cli.auth_status(host, env)
    except FileNotFoundError:
        return NOT_INSTALLED
    except (OSError, subprocess.SubprocessError, glab_cli.GlabError) as exc:
        logger.warning("⚠️ packages: glab sign-in not established (%s)", type(exc).__name__)
        return UNKNOWN
    if code == 0:
        return LOGGED_IN
    return NOT_LOGGED_IN if any(words in text.lower() for words in _NOT_SIGNED_IN) else UNKNOWN


def setup(cfg: WebappConfig) -> Dict[str, Any]:
    """``{checkout, suggested, source, second, remotes, glab: {state, host}}``.

    ``remotes`` are those of the saved checkout, else the suggested one; None when unread.
    ``glab`` is for the second remote's host, before one is picked for the GitLab host Settings names.
    """
    saved, second = cfg.release_checkout.strip(), cfg.release_second_remote.strip()
    suggested = "" if saved else suggest_checkout(cfg)
    checkout = saved or suggested
    remotes = remotes_of(checkout)
    if second:
        host = _remote_host(checkout, second) if remotes and second in remotes else None
    else:
        host = cfg.gitlab_host or glab_signin.DEFAULT_HOST
    return {
        "checkout": saved,
        "suggested": suggested,
        "source": cfg.release_source_remote.strip() or "origin",
        "second": second,
        "remotes": remotes,
        "glab": {"state": glab_state(host) if host else UNKNOWN,
                 "host": glab_signin.host_name(host) if host else ""},
    }
