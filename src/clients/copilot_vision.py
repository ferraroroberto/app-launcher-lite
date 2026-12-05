"""One Copilot CLI reply about some PNG screenshots, with every tool off.

The proof judge's path on a computer with no model hub: ``copilot -s`` with
the prompt on stdin and each screenshot passed by ``--attachment <file>``.
Copilot CLI 1.0.119 was probed reading two attached PNGs this way, with
``--available-tools=`` (no tool at all), on its default model and on
``claude-sonnet-5.5``, and naming each one's colour in order; 1.0.121 did the
same on ``mai-code-2-flash``. Every run names its model
(:mod:`src.launching.headless_model`).

The screenshots go to a fresh temporary folder that is the run's working
directory and is removed after it, so the run sees no repo and no project
instructions. Like the chief's handover distill, the launcher's session id
and ``COPILOT_ALLOW_ALL`` are kept out of the run's environment, so Lite's
hooks never take it for the chief or a lane.
"""

from __future__ import annotations

import base64
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional, Sequence

from src import runtime_files
from src.env_path import effective_path
from src.launching.headless_model import headless_model
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)


class CopilotVisionError(RuntimeError):
    """Copilot could not answer: not on PATH, a failed or timed-out run, or an empty reply."""


def copilot_exe() -> Optional[str]:
    """The ``copilot`` executable on the effective PATH; ``None`` when it is not installed."""
    return shutil.which("copilot", path=effective_path())


def ask_with_images(
    prompt: str, png_images: Sequence[str], *, model: str = "", timeout: float
) -> str:
    """Copilot's reply to ``prompt`` about ``png_images`` (base64 PNG, no ``data:`` prefix)."""
    exe = copilot_exe()
    if not exe:
        raise CopilotVisionError("copilot is not on PATH")
    folder = Path(tempfile.mkdtemp(prefix="lite-proof-judge-"))
    try:
        argv = [exe, "-s", "--no-ask-user", "--no-custom-instructions", "--disable-builtin-mcps",
                "--available-tools=", "--model", headless_model(model)]
        for i, data in enumerate(png_images):
            shot = folder / f"shot-{i + 1}.png"
            runtime_files.save_bytes(shot, base64.b64decode(data))
            argv += ["--attachment", str(shot)]
        env = {key: value for key, value in os.environ.items()
               if key not in ("APP_LAUNCHER_SESSION_ID", "COPILOT_ALLOW_ALL")}
        try:
            res = subprocess.run(  # noqa: S603 -- argv built here, no shell
                argv, input=prompt, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout, cwd=str(folder), env=env,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired as exc:
            raise CopilotVisionError(f"copilot did not answer within {int(timeout)} s") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise CopilotVisionError(f"copilot could not run ({type(exc).__name__})") from exc
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if res.returncode != 0:
        first = next((ln.strip() for ln in (res.stderr or "").splitlines() if ln.strip()), "no message")
        raise CopilotVisionError(f"copilot exited {res.returncode}: {first[:200]}")
    reply = (res.stdout or "").strip()
    if not reply:
        raise CopilotVisionError("copilot returned an empty reply")
    return reply
