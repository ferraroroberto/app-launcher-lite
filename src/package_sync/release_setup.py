"""What Settings offers for the second git host: the checkout, its remotes and glab's sign-in.

Read only. The sign-in check is ``glab auth status`` on glab's own login or this process's
environment, as the publisher runs it: no saved token is read, and only the state goes out.
"""

from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Optional

from src.clients import glab_cli, glab_signin
from src.git_utils import run_git
from src.package_sync.release_target import detect
from src.team_mirror import forge
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

LOGGED_IN, NOT_LOGGED_IN, NOT_INSTALLED, UNKNOWN = "logged-in", "not-logged-in", "not-installed", "unknown"

# glab's own words for "no usable sign-in", read live from glab 1.131; any other failure
# (a network error, say) leaves the sign-in unknown.
_NOT_SIGNED_IN = ("has not been authenticated", "401 unauthorized")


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
    """The :class:`~src.package_sync.release_target.Detection` fields, and ``glab: {state, host}``.

    ``glab`` is for the second remote's host; with no second remote, for the GitLab host Settings names.
    """
    found = detect(cfg)
    if found.second:
        host = _remote_host(found.checkout, found.second) if found.second in (found.remotes or []) else None
    else:
        host = cfg.gitlab_host or glab_signin.DEFAULT_HOST
    return {
        **asdict(found),
        "glab": {"state": glab_state(host) if host else UNKNOWN,
                 "host": glab_signin.host_name(host) if host else ""},
    }
