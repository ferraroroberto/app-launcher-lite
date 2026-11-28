"""Settings > GitLab > Test connection: two read-only calls, one verdict.

``GET user`` and, with a group set, ``GET groups/<group>``. Every way it can go
wrong is its own ``state``, and anything not recognised is ``unknown``, never
``ok``. The verdict names which sign-in was used, never what it holds.
"""

from __future__ import annotations

import json
import logging
import subprocess
from typing import Any, Dict
from urllib.parse import quote

from src.clients import glab_cli, glab_signin
from src.clients.gitlab import group_error
from src.clients.glab_cli import GlabError

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 20.0

OK = "ok"
NO_GLAB = "no_glab"
NO_SIGN_IN = "no_sign_in"
REJECTED = "rejected"
UNREACHABLE = "unreachable"
GROUP_UNREADABLE = "group_unreadable"
UNKNOWN = "unknown"

# glab's own words for each failure, read live from glab 1.131.
_NOT_SIGNED_IN = ("has not been authenticated", "glab auth login")
_NETWORK = (
    "dial tcp", "no such host", "refused", "x509", "tls:", "certificate",
    "timeout", "timed out", "deadline exceeded", "network is unreachable",
)


def _read(path: str, host: str) -> Any:
    out = glab_cli.run(["api", path], host=host, timeout=_TIMEOUT_SECONDS)
    try:
        return json.loads(out or "null")
    except ValueError:
        # A web page where the API's JSON should be: not a GitLab.
        return None


def _signed_in_anywhere(sign_in: glab_signin.SignIn, host: str, configured: str) -> bool:
    """False only when glab says it holds nothing for the host."""
    if sign_in.token or sign_in.source == glab_signin.SOURCE_ENVIRONMENT:
        return True
    try:
        _code, text = glab_cli.auth_status(host, glab_signin.child_env(sign_in, host, configured))
    except (OSError, subprocess.SubprocessError, GlabError):
        return True
    return _NOT_SIGNED_IN[0] not in text


def _classify(exc: GlabError, sign_in: glab_signin.SignIn, host: str, configured: str) -> str:
    if exc.kind == glab_cli.MISSING:
        return NO_GLAB
    if exc.kind == glab_cli.TIMEOUT:
        return UNREACHABLE
    text = str(exc).lower()
    if "401" in text:
        return REJECTED if _signed_in_anywhere(sign_in, host, configured) else NO_SIGN_IN
    if "403" in text:
        return REJECTED
    if any(words in text for words in _NOT_SIGNED_IN):
        return NO_SIGN_IN
    # A host that answers 404 to GET user is not a GitLab API.
    if any(words in text for words in _NETWORK) or "404" in text:
        return UNREACHABLE
    return UNKNOWN


def check_connection(group: str, host: str = "") -> Dict[str, str]:
    """``{"state", "detail", "source", "user"}`` for the saved sign-in, host and group."""
    glab_cli.forget_sign_in_probe()
    sign_in, configured = glab_cli.current_sign_in(host)
    name = glab_signin.host_name(host or configured)
    source = glab_signin.SOURCE_WORDS[sign_in.source]

    def verdict(state: str, detail: str, user: str = "", used: str = source) -> Dict[str, str]:
        logger.info("ℹ️ GitLab connection test: %s (%s)", state, used or "no sign-in")
        return {"state": state, "detail": detail, "source": used, "user": user}

    if sign_in.problem:
        return verdict(sign_in.problem, sign_in.detail)
    try:
        me = _read("user", host)
    except GlabError as exc:
        state = _classify(exc, sign_in, host, configured)
        if state == NO_GLAB:
            return verdict(state, "glab is not installed or not on PATH", used="")
        if state == NO_SIGN_IN:
            return verdict(state, f"no token or glab sign-in for {name}", used="")
        return verdict(state, f"{name}: {exc}")
    user = str(me.get("username") or "") if isinstance(me, dict) else ""
    if not user:
        return verdict(UNREACHABLE, f"{name} did not answer as a GitLab API")
    group = (group or "").strip().strip("/")
    if group:
        try:
            _read(f"groups/{quote(group, safe='')}?with_projects=false", host)
        except GlabError as exc:
            why = group_error(group, exc, host)
            return verdict(GROUP_UNREADABLE, f"signed in, but the group did not read: {why}", user)
    read = "the user and the group" if group else "the user (no group is set)"
    return verdict(OK, f"{name} answered; read {read}", user)
