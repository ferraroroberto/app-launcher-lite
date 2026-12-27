"""Bring this checkout's packages in line with ``requirements.txt`` before the webapp starts.

What is missing, what pip gets and whether it worked is the shared
``sync_requirements`` of the pinned fleet-helpers package, the same check the
Restart sheet runs. ``tray_lifecycle.ps1`` runs this module before it starts the
tray, and the tray runs it before every webapp it spawns. This module adds what
those two restart paths need on top:

* **A time budget.** Lines go to pip one at a time within
  :data:`INSTALL_BUDGET_S`, so a failing one never blocks another.
* **A failure is not retried at once.** It is kept in
  ``webapp/requirements-sync.json``; the same unmet lines are not installed again
  for :data:`RETRY_AFTER_S`, so an offline PC does not pay the timeout per restart.
* **It never stops a start.** A failed install is reported and the webapp starts
  on what is installed.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
MEMO_FILE = ROOT / "webapp" / "requirements-sync.json"
RESTART_LOG = ROOT / "webapp" / "restart.log"

# All installs of one check together. restart_check gives tray.bat 180 s, and the
# stop, the tray start and its 30 s build check have to fit beside this.
INSTALL_BUDGET_S = 100.0
# Long enough to cover one restart's two checks and a self-heal's retries.
RETRY_AFTER_S = 600.0
_ERROR_MAX = 300

CURRENT = "ok"
INSTALLED = "installed"
FAILED = "failed"
#: Not this checkout's own environment; ``detail`` says so.
SKIPPED = "skipped"

#: Hands pip its arguments within a number of seconds; ``None`` on success, else pip's own error.
Installer = Callable[[Sequence[str], float], Optional[str]]


@dataclass(frozen=True)
class SyncResult:
    state: str
    detail: str = ""

    def text(self) -> str:
        if self.state == INSTALLED:
            return f"packages installed: {self.detail}"
        if self.state == FAILED:
            return f"package install failed: {self.detail}; starting on the installed packages"
        if self.state == SKIPPED:
            return f"package check skipped: {self.detail}"
        return "packages match requirements.txt"


def _python() -> str:
    """The console interpreter beside this one: the tray runs under ``pythonw``."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console) if exe.name.lower() == "pythonw.exe" and console.is_file() else str(exe)


def pip_install(args: Sequence[str], timeout_s: float) -> Optional[str]:
    """Run ``pip install`` with ``args``; ``None`` on success, else pip's own error."""
    argv = [_python(), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
            "--retries", "1", "-q", *args]
    try:
        # A `file:./...` wheel path is relative to the repo root.
        done = subprocess.run(argv, cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout_s, check=False,
                              creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return f"pip did not finish within {timeout_s:.0f}s"
    except OSError as exc:
        return f"pip could not be started ({exc})"
    if done.returncode == 0:
        return None
    said = [ln.strip() for ln in (done.stderr or done.stdout or "").splitlines() if ln.strip()]
    errors = [ln for ln in said if ln.startswith("ERROR:")]
    return (errors or said or [f"pip exited {done.returncode}"])[0][:_ERROR_MAX]


def _recent_failure(lines: Sequence[str], now: float) -> Optional[str]:
    memo = read_json_or(MEMO_FILE, {}, "requirements check", expect=dict)
    if memo.get("lines") == list(lines) and 0 <= now - float(memo.get("at") or 0) < RETRY_AFTER_S:
        return str(memo.get("error") or "unknown error")
    return None


def _keep_failure(lines: Sequence[str], error: str, now: float) -> None:
    try:
        runtime_files.make_dirs(MEMO_FILE.parent)
        atomic_write_json(MEMO_FILE, {"at": now, "lines": list(lines), "error": error})
    except OSError as exc:
        logger.warning(f"⚠️ requirements check: could not keep the failure ({exc})")


class _Attempt:
    """The installer given to ``sync_requirements``: the budget and the failure memo around pip."""

    def __init__(self, install: Installer, clock: Callable[[], float]) -> None:
        self.install, self.clock = install, clock
        self.known: Optional[str] = None
        self.left: List[str] = []

    def __call__(self, lines: List[str]) -> Tuple[int, str]:
        self.known = _recent_failure(lines, self.clock())
        if self.known is not None:
            return 1, self.known
        # `-r <file>` is one request: the shared check found a line only pip can read.
        requests = [lines] if lines[0] == "-r" else [[line] for line in lines]
        deadline = self.clock() + INSTALL_BUDGET_S
        errors: Dict[str, str] = {}
        for args in requests:
            left = deadline - self.clock()
            error = self.install(args, left) if left > 0 else "no time left in this restart"
            if error is not None:
                errors[args[0]] = error
        # What the next check will find unmet, so its lines match the memo's.
        self.left = (lines if lines[0] == "-r" else list(errors)) or list(lines)
        return (1, "\n".join(f"{line}: {error}" for line, error in errors.items())) if errors else (0, "")


def _install_new_helpers(install: Installer) -> None:
    """Install the pinned fleet-helpers over one too old to have ``sync_requirements``.

    Code can arrive without its packages (a ``git pull`` typed by hand), and this
    is the step that has to put that right. Only in this checkout's own ``.venv``.
    """
    if Path(sys.prefix).resolve().parent != ROOT:
        return
    lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    pin = next(line.strip() for line in lines if line.startswith("fleet-helpers"))
    error = install(["--no-deps", pin], INSTALL_BUDGET_S)
    if error is not None:
        raise RuntimeError(f"{pin}: {error}")
    sys.modules.pop("src.self_update", None)


def sync(*, install: Installer = pip_install, clock: Callable[[], float] = time.time) -> SyncResult:
    """Install what ``requirements.txt`` asks for and this environment lacks. Never raises."""
    attempt = _Attempt(install, clock)
    try:
        try:
            from src.self_update import sync_requirements
        except ImportError:
            _install_new_helpers(install)
            from src.self_update import sync_requirements
        found = sync_requirements(ROOT / "requirements.txt", attempt)
    except Exception as exc:  # noqa: BLE001 — a failed check must never stop the webapp from starting
        logger.exception("❌ requirements check failed")
        return SyncResult(FAILED, f"the check itself failed ({type(exc).__name__}: {exc})")
    if found.state != FAILED:
        return SyncResult(found.state, found.detail)
    if attempt.known is not None:
        return SyncResult(FAILED, attempt.known)
    _keep_failure(attempt.left, found.detail, clock())
    return SyncResult(FAILED, found.detail)


def main() -> int:
    """``tray_lifecycle.ps1``'s step before it starts the tray; exit 1 when an install failed."""
    # tray.bat's console is not UTF-8, and pip's errors may hold any character.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")
    result = sync()
    logger.info(result.text())
    if result.state in (INSTALLED, FAILED):
        try:
            runtime_files.make_dirs(RESTART_LOG.parent)
            with runtime_files.open_for_write(RESTART_LOG, "a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now():%Y-%m-%dT%H:%M:%S} {result.text()}\n")
        except OSError as exc:
            logger.warning(f"⚠️ could not write {RESTART_LOG.name} ({exc})")
    return 1 if result.state == FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
