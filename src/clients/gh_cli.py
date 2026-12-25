"""One ``gh`` command for the repos whose ``origin`` is on GitHub; ``gh`` uses its own sign-in.

GitLab is the forge the app runs on (:mod:`src.clients.glab_cli`). ``gh`` is asked only about a
repo that itself lives on GitHub: a team mirror there, and a package sync's superseded pull requests.
"""

from __future__ import annotations

import subprocess
from typing import Sequence

from src.subprocess_flags import NO_WINDOW


class GhError(RuntimeError):
    """``gh`` is missing, timed out, or refused; the message is its last output line."""


def run(args: Sequence[str], *, timeout: float) -> str:
    """The command's output; :class:`GhError` when it did not run or exited non-zero."""
    try:
        proc = subprocess.run(
            ["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=timeout, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GhError(f"gh could not run: {type(exc).__name__}") from exc
    if proc.returncode != 0:
        lines = [l.strip() for l in (proc.stderr or proc.stdout or "").splitlines() if l.strip()]
        raise GhError(f"gh {' '.join(args[:2])}: {lines[-1] if lines else 'exit ' + str(proc.returncode)}")
    return proc.stdout
