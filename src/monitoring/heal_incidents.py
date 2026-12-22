"""The last few webapp incidents the tray had to end with a forced restart.

The tray writes one compact record per incident to ``webapp/heal-incidents.json``
and Settings > Diagnostics lists them, small enough for one phone screenshot. The
dated detail (tracebacks, pids) is in ``webapp/watchdog.log``.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.monitoring import webapp_stderr

logger = logging.getLogger(__name__)

INCIDENTS_FILE = Path(__file__).resolve().parents[2] / "webapp" / "heal-incidents.json"
#: What one phone screen holds at four lines each.
MAX_INCIDENTS = 4
#: The saved file's length for an error; the log has it whole.
ERROR_MAX = 120
#: The page's: about one phone line, so an incident stays within its four.
PAGE_ERROR_MAX = 46

# What src/monitoring/stall_watch.py writes: its dated line, then (a blocked loop) or
# before it (native code held the interpreter) every thread's stack.
_STALL_LINE = re.compile(r"^(\S+ \S+) \[ERROR\] (event loop blocked for|no Python code ran for)")
_THREAD_LINE = re.compile(r"^(?:Current thread|Thread) 0x")
_FRAME_LINE = re.compile(r'^  File "(?:.*[\\/])?([^\\/"]+)", line (\d+) in (.+)$')


def clip(text: str, limit: int = ERROR_MAX) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def _main_thread_frame(lines: List[str]) -> Optional[str]:
    """The innermost frame of the last stack in ``lines``: faulthandler prints the main thread's last."""
    top: Optional[str] = None
    want = False
    for line in lines:
        if _THREAD_LINE.match(line):
            want = True
        elif want and (frame := _FRAME_LINE.match(line)):
            top = f"{frame[1]}:{frame[2]} {frame[3]}"
            want = False
    return top


def last_stall_frame() -> Optional[str]:
    """Where the event loop was stuck in the newest stall dump, with the dump's time.

    Reads the running webapp's output, then the previous run's: a spawn moves the
    dump of the run it replaced to ``.1``.
    """
    for path in (webapp_stderr.LOG_PATH, webapp_stderr.previous_path(webapp_stderr.LOG_PATH)):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        marks = [(i, m) for i, line in enumerate(lines) if (m := _STALL_LINE.match(line))]
        if not marks:
            continue
        at, mark = marks[-1]
        if mark[2].startswith("event loop"):
            stacks = lines[at + 1:]
        else:
            stacks = lines[marks[-2][0] + 1 if len(marks) > 1 else 0:at]
        frame = _main_thread_frame(stacks)
        if frame:
            return f"{frame} (dump {mark[1][5:16]})"
    return None


def read() -> List[Dict[str, Any]]:
    """The kept incidents, newest first."""
    raw = read_json_or(INCIDENTS_FILE, {}, "heal incidents", expect=dict)
    rows = raw.get("incidents")
    return [r for r in rows if isinstance(r, dict)][:MAX_INCIDENTS] if isinstance(rows, list) else []


def _write(rows: List[Dict[str, Any]]) -> None:
    try:
        runtime_files.make_dirs(INCIDENTS_FILE.parent)
        atomic_write_json(INCIDENTS_FILE, {"incidents": rows[:MAX_INCIDENTS]})
    except OSError as exc:
        logger.warning(f"⚠️ heal incident not kept ({exc})")


def add(row: Dict[str, Any]) -> None:
    _write([row, *read()])


def amend_last(**changes: Any) -> None:
    rows = read()
    if rows:
        _write([{**rows[0], **changes}, *rows[1:]])


def page_row(row: Dict[str, Any]) -> Dict[str, str]:
    """One incident as Settings > Diagnostics shows it."""
    error = str(row.get("error") or "")
    why = f"restart: {clip(error, PAGE_ERROR_MAX)}" if error else str(row.get("trigger") or "")
    parts = [str(row.get("saw") or "state unknown"), why]
    if row.get("stall"):
        parts.append(f"stuck in {row['stall']}")
    return {
        "at": str(row.get("at") or ""),
        "outcome": clip(str(row.get("outcome") or ""), PAGE_ERROR_MAX),
        "reason": " · ".join(p for p in parts if p),
    }


def summary(row: Dict[str, Any]) -> str:
    """One incident's whole reason, for the saved file."""
    parts = [str(row.get("saw") or "state unknown"), str(row.get("trigger") or "")]
    parts.append(str(row.get("error") or ""))
    if row.get("stall"):
        parts.append(f"stuck in {row['stall']}")
    return " · ".join(p for p in parts if p)
