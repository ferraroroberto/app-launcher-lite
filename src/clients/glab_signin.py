"""Which sign-in a ``glab`` call gets, without ever showing the token.

Order: the Settings token location (a glab config folder or its ``config.yml``,
passed as ``GLAB_CONFIG_DIR``, or a file holding only the token, passed as
``GITLAB_TOKEN``). With none set: a token already in this process's environment,
then glab's own sign-in, then ``GITLAB_TOKEN`` in the checkout's ``.env``.

A token this module reads travels only to the configured instance
(``gitlab_host``, else gitlab.com), with ``GITLAB_HOST`` naming it; a call to
any other host goes without it. A set location that is missing or unusable is
its own problem, never a quiet fall-back to another sign-in.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

from src.webapp_config import load_webapp_config

logger = logging.getLogger(__name__)

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
ENV_TOKEN_KEY = "GITLAB_TOKEN"
DEFAULT_HOST = "gitlab.com"
# Holds a helper that resolves its own host (copilot's gitlab_namespace) to the token's one.
PINNED_HOST_ENV = "LAUNCHER_GITLAB_HOST"
# glab's own token variables; a set location must win over any of them.
TOKEN_VARS = ("GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN")
# A token is under 100 characters; anything much longer is some other file.
_MAX_TOKEN_FILE_BYTES = 4096
_GLAB_CONFIG_NAME = "config.yml"

SOURCE_CONFIG_DIR = "settings_config_dir"
SOURCE_TOKEN_FILE = "settings_token_file"
SOURCE_ENVIRONMENT = "environment"
SOURCE_GLAB = "glab"
SOURCE_ENV_FILE = "env_file"
SOURCE_WORDS = {
    SOURCE_CONFIG_DIR: "the glab config folder set in Settings",
    SOURCE_TOKEN_FILE: "the token file set in Settings",
    SOURCE_ENVIRONMENT: "GITLAB_TOKEN from the server's environment",
    SOURCE_GLAB: "glab's own sign-in",
    SOURCE_ENV_FILE: "GITLAB_TOKEN in .env",
}

PROBLEM_MISSING = "location_missing"
PROBLEM_UNUSABLE = "location_unusable"


@dataclass(frozen=True)
class SignIn:
    source: str
    # Kept out of repr so a logged or asserted object never prints it.
    token: str = field(default="", repr=False)
    config_dir: str = ""
    problem: str = ""
    detail: str = ""


def settings() -> Tuple[str, str]:
    """``(token location, GitLab host)`` as saved in the webapp config."""
    cfg = load_webapp_config()
    return cfg.gitlab_token_location, cfg.gitlab_host


def host_name(host: str) -> str:
    """``host[:port]`` of a host as typed (a scheme or path dropped); gitlab.com when empty."""
    raw = (host or "").strip().rstrip("/")
    if not raw:
        return DEFAULT_HOST
    return urlparse(raw if "//" in raw else f"//{raw}").netloc.rsplit("@", 1)[-1].lower() or DEFAULT_HOST


def _unusable(source: str, why: str) -> SignIn:
    return SignIn(source, problem=PROBLEM_UNUSABLE, detail=why)


def _from_location(location: str) -> SignIn:
    path = Path(os.path.expandvars(os.path.expanduser(location)))
    if not path.is_absolute():
        return _unusable(SOURCE_TOKEN_FILE, "the GitLab token location must be a full path")
    try:
        if not path.exists():
            # glab would create a missing folder and then report no sign-in.
            return SignIn(SOURCE_TOKEN_FILE, problem=PROBLEM_MISSING,
                          detail="the GitLab token location does not exist")
        if path.is_dir():
            if (path / _GLAB_CONFIG_NAME).is_file():
                return SignIn(SOURCE_CONFIG_DIR, config_dir=str(path))
            return _unusable(SOURCE_CONFIG_DIR, "the GitLab token location is a folder with no config.yml")
        if path.name.lower() == _GLAB_CONFIG_NAME:
            return SignIn(SOURCE_CONFIG_DIR, config_dir=str(path.parent))
        if path.stat().st_size > _MAX_TOKEN_FILE_BYTES:
            return _unusable(SOURCE_TOKEN_FILE, "the token file is too large to hold only a token")
        token = path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError) as exc:
        # The exception's own text can carry file bytes, so only its type is said.
        return _unusable(SOURCE_TOKEN_FILE, f"the GitLab token location could not be read ({type(exc).__name__})")
    if not token:
        return _unusable(SOURCE_TOKEN_FILE, "the token file is empty")
    if len(token.split()) != 1 or "=" in token:
        return _unusable(SOURCE_TOKEN_FILE, "the token file holds more than a token")
    return SignIn(SOURCE_TOKEN_FILE, token=token)


def env_file_token() -> Tuple[str, str]:
    """``(token, problem)`` from ``.env``; both empty when the file or the key is not there."""
    try:
        if not ENV_FILE.is_file():
            return "", ""
        text = ENV_FILE.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        return "", f".env could not be read ({type(exc).__name__})"
    token = ""
    for line in text.splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        if sep and key.strip() == ENV_TOKEN_KEY:
            token = value.strip().strip("\"'").strip()
    return token, ""


def resolve(location: str, has_own_sign_in: Callable[[], bool]) -> SignIn:
    """The sign-in for the saved ``location``.

    ``has_own_sign_in`` asks glab whether its own sign-in works for the host; it
    is called only when ``.env`` offers a token that sign-in would outrank.
    """
    location = (location or "").strip().strip('"').strip()
    if location:
        return _from_location(location)
    if any(os.environ.get(var, "").strip() for var in TOKEN_VARS):
        return SignIn(SOURCE_ENVIRONMENT)
    token, problem = env_file_token()
    if (not token and not problem) or has_own_sign_in():
        return SignIn(SOURCE_GLAB)
    if problem:
        return _unusable(SOURCE_ENV_FILE, problem)
    return SignIn(SOURCE_ENV_FILE, token=token)


def child_env(
    sign_in: SignIn, host: str, configured_host: str, base: Optional[Dict[str, str]] = None
) -> Dict[str, str]:
    """The environment for one ``glab`` call against ``host`` (empty means the configured one)."""
    env = dict(os.environ if base is None else base)
    if host:
        env["GITLAB_HOST"] = host
    if sign_in.source in (SOURCE_CONFIG_DIR, SOURCE_TOKEN_FILE):
        for var in TOKEN_VARS:
            env.pop(var, None)
    if sign_in.config_dir:
        env["GLAB_CONFIG_DIR"] = sign_in.config_dir
    if sign_in.token:
        if host_name(host or configured_host) == host_name(configured_host):
            env["GITLAB_TOKEN"] = sign_in.token
            env["GITLAB_HOST"] = configured_host or DEFAULT_HOST
        else:
            logger.info("ℹ️ glab: the GitLab token is for another host, so this call goes without it")
    return env
