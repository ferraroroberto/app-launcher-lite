"""Bring this checkout's packages in line with ``requirements.txt`` before the webapp starts.

A pull can move a pin or add a package; a restart then runs new code on old
packages. ``tray_lifecycle.ps1`` runs this module before it starts the tray, and
the tray runs it before every webapp it spawns, so each restart path checks. The
check reads installed metadata only; pip runs just for the lines that are missing
or at the wrong version, one line at a time so a failing one never blocks another.

* **It never stops a start.** A failed install is reported and the webapp starts
  on what is installed.
* **A failure is not retried at once.** It is kept in
  ``webapp/requirements-sync.json``; the same unmet lines are not installed again
  for :data:`RETRY_AFTER_S`, so an offline PC does not pay the timeout per restart.
* **Only this checkout's own ``.venv``.** A linked worktree shares the primary's
  through a junction, and installing from there would move the primary's packages.
"""

from __future__ import annotations

import importlib
import logging
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlsplit

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import InvalidWheelFilename, parse_wheel_filename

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

CURRENT = "current"
INSTALLED = "installed"
FAILED = "failed"
#: The check did not apply here, or could not be made; ``detail`` says why.
SKIPPED = "skipped"

VersionOf = Callable[[str], Optional[str]]
Installer = Callable[[str, float], Optional[str]]


@dataclass(frozen=True)
class SyncResult:
    state: str
    lines: Tuple[str, ...] = ()
    detail: str = ""

    def text(self) -> str:
        if self.state == INSTALLED:
            return f"packages installed: {', '.join(self.lines)}"
        if self.state == FAILED:
            return f"package install failed: {self.detail}; starting on the installed packages"
        if self.state == SKIPPED:
            return f"package check skipped: {self.detail}"
        return "packages match requirements.txt"


def installed_version(name: str) -> Optional[str]:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _satisfied(req: Requirement, version_of: VersionOf) -> bool:
    have = version_of(req.name)
    if have is None:
        return False
    if req.url is None:
        return req.specifier.contains(have, prereleases=True)
    try:
        wanted = parse_wheel_filename(unquote(urlsplit(req.url).path).rsplit("/", 1)[-1])[1]
    except InvalidWheelFilename:
        return True  # a URL that names no version: installed is all that can be told
    return str(wanted) == have


def unmet(requirements: str, version_of: VersionOf = installed_version) -> List[str]:
    """The requirement lines this environment does not satisfy, as pip takes them."""
    found = []
    for raw in requirements.splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith(("#", "-")):
            continue
        req = Requirement(line)
        if req.marker is not None and not req.marker.evaluate():
            continue
        if not _satisfied(req, version_of):
            found.append(line)
    return found


def _python() -> str:
    """The console interpreter beside this one: the tray runs under ``pythonw``."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console) if exe.name.lower() == "pythonw.exe" and console.is_file() else str(exe)


def pip_install(line: str, timeout_s: float) -> Optional[str]:
    """Install one requirement line; ``None`` on success, else pip's own error."""
    argv = [_python(), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
            "--retries", "1", "-q", line]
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


def _foreign_environment() -> Optional[str]:
    """Why this interpreter's packages are not this checkout's to change, or ``None``."""
    if sys.prefix == sys.base_prefix:
        return "not running in a virtual environment"
    if ROOT not in Path(sys.prefix).resolve().parents:
        return "the virtual environment belongs to another checkout"
    return None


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


def sync(
    *,
    install: Installer = pip_install,
    version_of: VersionOf = installed_version,
    clock: Callable[[], float] = time.time,
) -> SyncResult:
    """Install what ``requirements.txt`` asks for and this environment lacks. Never raises."""
    try:
        foreign = _foreign_environment()
        if foreign is not None:
            return SyncResult(SKIPPED, detail=foreign)
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        lines = unmet(requirements, version_of)
        if not lines:
            return SyncResult(CURRENT)
        known = _recent_failure(lines, clock())
        if known is not None:
            return SyncResult(FAILED, tuple(lines), known)
        return _install(requirements, lines, install, version_of, clock)
    except (OSError, UnicodeDecodeError, InvalidRequirement) as exc:
        return SyncResult(SKIPPED, detail=f"requirements.txt could not be read ({exc})")
    except Exception as exc:  # noqa: BLE001 — a failed check must never stop the webapp from starting
        logger.exception("❌ requirements check failed")
        return SyncResult(SKIPPED, detail=f"{type(exc).__name__}: {exc}")


def _install(requirements: str, lines: List[str], install: Installer, version_of: VersionOf,
             clock: Callable[[], float]) -> SyncResult:
    logger.info(f"installing {', '.join(lines)}")
    deadline = clock() + INSTALL_BUDGET_S
    errors: Dict[str, str] = {}
    for line in lines:
        left = deadline - clock()
        error = install(line, left) if left > 0 else "no time left in this restart"
        if error is not None:
            errors[line] = error
    importlib.invalidate_caches()
    # pip's exit code is not the outcome: read the environment again.
    still = unmet(requirements, version_of)
    if not still:
        return SyncResult(INSTALLED, tuple(lines))
    detail = "; ".join(
        f"{line}: {errors.get(line, 'still not at the asked version after the install')}" for line in still
    )
    _keep_failure(still, detail, clock())
    return SyncResult(FAILED, tuple(still), detail)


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
