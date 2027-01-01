"""The one way the webapp runs ``glab``.

Where it runs, which sign-in it gets (:mod:`src.clients.glab_signin`) and what a
failure says. ``glab mr create`` consults the git remotes of its working
directory even with ``--repo`` given, so every call runs in an empty folder of
its own: the remotes of whatever checkout serves the webapp never matter.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from src.clients import glab_signin
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

# The command a throwaway instance runs instead of the real ``glab``: a JSON
# list of argv. Unset everywhere real.
GLAB_CMD_ENV = "LAUNCHER_GLAB_CMD"
_NEUTRAL_DIR_NAME = "app-launcher-lite-glab"
# How long the answer to "does glab's own sign-in work for this host" is reused,
# so a pipeline sweep does not ask once per call.
_SIGN_IN_TTL_SECONDS = 300.0
_SIGN_IN_TIMEOUT_SECONDS = 20.0
# GitLab's token prefixes (glpat-, glptt-, gloas-...), scrubbed from any error text.
_TOKEN_SHAPE = re.compile(r"\bgl[a-z]{2,5}-[A-Za-z0-9_.\-]{8,}")
_DETAIL_CHARS = 300

# Failure kinds, beside the sign-in problems of :mod:`glab_signin`.
MISSING = "missing"
TIMEOUT = "timeout"
FAILED = "failed"

_probe_lock = threading.Lock()
_probes: Dict[Tuple[str, ...], Tuple[float, bool]] = {}


class GlabError(RuntimeError):
    """``glab`` missing, timed out, unauthenticated, or non-zero exit."""

    def __init__(self, message: str, *, kind: str = FAILED) -> None:
        super().__init__(message)
        self.kind = kind


def _argv_prefix() -> List[str]:
    """``["glab"]``, or the argv :data:`GLAB_CMD_ENV` names.

    A malformed value is a :class:`GlabError`, never a quiet fall-back to the
    real ``glab``: the instance that set it meant to stay off real GitLab.
    """
    raw = os.environ.get(GLAB_CMD_ENV, "").strip()
    if not raw:
        return ["glab"]
    try:
        argv = json.loads(raw)
    except ValueError:
        argv = None
    if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv)):
        raise GlabError(f"{GLAB_CMD_ENV} must be a JSON list of strings")
    return argv


def _spawn(
    args: Sequence[str], env: Dict[str, str], timeout: float, stdin_text: Optional[str] = None
) -> subprocess.CompletedProcess:
    cwd = Path(tempfile.gettempdir()) / _NEUTRAL_DIR_NAME
    cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [*_argv_prefix(), *args],
        # An empty string closes stdin at once, so no prompt can wait for an answer.
        input=stdin_text or "",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(cwd),
        # git stops looking for a repository above the empty folder.
        env={**env, "GIT_CEILING_DIRECTORIES": str(cwd.parent)},
        creationflags=NO_WINDOW,
    )


def scrub(text: str, token: str = "") -> str:
    """``text`` with ``token`` and anything shaped like a GitLab token removed."""
    if token:
        text = text.replace(token, "[redacted]")
    return _TOKEN_SHAPE.sub("[redacted]", text)


def _error_detail(proc: subprocess.CompletedProcess, token: str) -> str:
    """glab's message as one line: what follows its last ``ERROR`` banner, when it drew one."""
    lines = [line.strip() for line in (proc.stderr or proc.stdout or "").splitlines() if line.strip()]
    banners = [i for i, line in enumerate(lines) if line == "ERROR"]
    if banners:
        lines = lines[banners[-1] + 1:]
    return scrub(" ".join(lines), token)[:_DETAIL_CHARS] or "no output"


def auth_status(host: str, env: Dict[str, str]) -> Tuple[int, str]:
    """``glab auth status`` for ``host``: its exit code and its text on one line."""
    proc = _spawn(
        ["auth", "status", "--hostname", glab_signin.host_name(host)], env, _SIGN_IN_TIMEOUT_SECONDS,
    )
    return proc.returncode, " ".join(f"{proc.stdout}\n{proc.stderr}".split())


def _has_own_sign_in(host: str) -> bool:
    env = {**os.environ, "GITLAB_HOST": host or glab_signin.DEFAULT_HOST}
    key = (glab_signin.host_name(host), env.get("GLAB_CONFIG_DIR", ""))
    with _probe_lock:
        hit = _probes.get(key)
        if hit and time.monotonic() - hit[0] < _SIGN_IN_TTL_SECONDS:
            return hit[1]
        try:
            code, _text = auth_status(host, env)
        except (OSError, subprocess.SubprocessError) as exc:
            # Not cached: the call that follows reports what is really wrong.
            logger.warning("⚠️ glab auth status did not run: %s", type(exc).__name__)
            return False
        _probes[key] = (time.monotonic(), code == 0)
        return code == 0


def forget_sign_in_probe() -> None:
    """Ask glab again next time (the connection test, and tests)."""
    with _probe_lock:
        _probes.clear()


def current_sign_in(host: str = "") -> Tuple[glab_signin.SignIn, str]:
    """``(sign-in, configured host)`` for a call against ``host``."""
    location, configured = glab_signin.settings()
    asked = host or configured
    return glab_signin.resolve(location, lambda: _has_own_sign_in(asked)), configured


def env_for(host: str = "") -> Dict[str, str]:
    """The environment a ``glab`` call against ``host`` gets; for a helper that spawns glab itself."""
    sign_in, configured = current_sign_in(host)
    if sign_in.problem:
        raise GlabError(sign_in.detail, kind=sign_in.problem)
    return glab_signin.child_env(sign_in, host, configured)


def run(
    args: Sequence[str], *, host: str = "", timeout: float, stdin_text: Optional[str] = None
) -> str:
    """Run ``glab <args>`` and return stdout; :class:`GlabError` on any failure."""
    sign_in, configured = current_sign_in(host)
    if sign_in.problem:
        name = " ".join(args[:2])
        logger.warning("⚠️ glab %s not run: %s", name, sign_in.detail)
        raise GlabError(f"glab {name}: {sign_in.detail}", kind=sign_in.problem)
    return _run(args, glab_signin.child_env(sign_in, host, configured), timeout, stdin_text, sign_in.token)


def run_own(args: Sequence[str], *, host: str, timeout: float) -> str:
    """:func:`run` on glab's own login or this process's environment: no saved token is read or passed."""
    return _run(args, {**os.environ, "GITLAB_HOST": host}, timeout)


def _run(
    args: Sequence[str], env: Dict[str, str], timeout: float, stdin_text: Optional[str] = None, token: str = ""
) -> str:
    name = " ".join(args[:2])
    try:
        proc = _spawn(args, env, timeout, stdin_text)
    except FileNotFoundError as exc:
        raise _failure(name, "glab is not installed or not on PATH", MISSING) from exc
    except subprocess.TimeoutExpired as exc:
        # The exception's own text quotes the whole argv, so it is not repeated.
        raise _failure(name, f"timed out after {timeout:g}s", TIMEOUT) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise _failure(name, f"could not run ({type(exc).__name__})", FAILED) from exc
    if proc.returncode != 0:
        detail = _error_detail(proc, token)
        logger.warning("⚠️ glab %s exited %s: %s", name, proc.returncode, detail)
        raise GlabError(f"glab {name} exited {proc.returncode}: {detail}")
    return proc.stdout


def _failure(name: str, why: str, kind: str) -> GlabError:
    logger.warning("⚠️ glab %s: %s", name, why)
    return GlabError(f"glab {name}: {why}", kind=kind)
