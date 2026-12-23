"""Whether any queued plan row could start, asked of the chief's own drain rule.

The rule lives in the Copilot folder (``chief_ops.py startable``, which runs
drain's row checks), so the launcher runs it as a child process rather than
keep a second copy. Anything that stops it answering (no such verb in the
folder, glab not signed in, a read that failed, a timeout) is unknown
(``startable`` ``None``), never "nothing can start".
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from src._fleet_contract import fleet_python
from src.board.owner import owner_checks
from src.chief.lanes.fallback_wake import RowCheck
from src.clients import gitlab as forge
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

#: The verb reads the Board and one issue or two per queued row. The doorbell
#: waits on this answer, so a hung ``glab`` is cut off rather than waited out.
TIMEOUT_SECONDS = 45.0

#: The env var ``chief_ops`` reads to leave the caller's own card out of the busy
#: repos. The chief is not a worker, so its own folder must not read as busy.
_CALLER_SID_ENV = "APP_LAUNCHER_SESSION_ID"

_PREFIX = "STARTABLE="
_VERDICTS = {"yes": True, "no": False}


def parse(stdout: str) -> RowCheck:
    """The ``STARTABLE=`` line as a :class:`RowCheck`; no such line is unknown."""
    for line in stdout.splitlines():
        if line.startswith(_PREFIX):
            value, _, detail = line[len(_PREFIX):].partition(" ")
            return RowCheck(_VERDICTS.get(value), detail.removeprefix("reason=").strip())
    return RowCheck(None, "no STARTABLE line")


def check_rows(fleet_config_dir: str, plan_file: str, chief_sid: str) -> RowCheck:
    """Run ``chief_ops.py startable`` as the chief would. Blocking; never raises."""
    root = Path(str(fleet_config_dir or "").strip())
    script = root / "skills" / "_lib" / "chief_ops.py"
    if not str(fleet_config_dir or "").strip() or not script.is_file():
        return RowCheck(None, "the Copilot folder has no chief_ops.py")
    try:
        env = owner_checks.cli_env()
        env[_CALLER_SID_ENV] = chief_sid
        proc = subprocess.run(  # noqa: S603 -- fixed script under the configured Copilot folder
            [str(fleet_python(root)), str(script), "startable", "--plan-file", str(plan_file)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=TIMEOUT_SECONDS, creationflags=NO_WINDOW, env=env,
        )
    except forge.GlabError as exc:
        return RowCheck(None, f"GitLab sign-in unusable: {exc}")
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("⚠️ chief fallback: startable check did not run: %s", exc)
        return RowCheck(None, f"check did not run ({type(exc).__name__})")
    result = parse(proc.stdout)
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()
        logger.warning(
            "⚠️ chief fallback: startable check exited %d: %s",
            proc.returncode, tail[-1] if tail else "no output",
        )
        return RowCheck(None, f"check exited {proc.returncode}")
    return result
