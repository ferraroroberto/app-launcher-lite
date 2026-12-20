"""A retry after a refused dispatch keeps the mode it was first asked in.

A refusal (occupied repo, worker cap, a launcher that did not answer) says nothing about the
mode, so a retry that adds `--mode yolo` is the chief escalating on its own. `dispatch` records
every attempt that did not start a lane under the issue's ref; for `RETRY_WINDOW_SECONDS` after
it, a `yolo` dispatch of that ref is refused. A dispatch that starts a lane clears the record.
The ledger is `chief-dispatch-refused.json` beside the other chief state files.

A ledger that cannot be read refuses a `yolo` dispatch rather than passing it: yolo is the one
mode the check can say no to, and not knowing is not a pass.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional

from active_issue import _iso_z, _now, read_rows, state_file, state_lock, write_rows

from . import lite_leftovers

LOGGER = logging.getLogger(__name__)
LEDGER_FILENAME = "chief-dispatch-refused.json"
# A retry follows its refusal within minutes; past this the owner's own request is a fresh one.
RETRY_WINDOW_SECONDS = 900.0


def _fresh(row: Any, now: datetime) -> bool:
    try:
        at = datetime.fromisoformat(str(row.get("at")).replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return False
    return (now - at).total_seconds() < RETRY_WINDOW_SECONDS


def escalation_refusal(ref: str, mode: str) -> Optional[str]:
    """Why a `yolo` dispatch of `ref` is refused as a retry of a refused start, else None."""
    if mode != "yolo":
        return None
    try:
        rows = lite_leftovers.rows_checked(state_file(LEDGER_FILENAME))
    except lite_leftovers.Unreadable as exc:
        return f"yolo retry not ruled out: {exc}"
    row = rows.get(ref.lower())
    if isinstance(row, dict) and row.get("mode") != "yolo" and _fresh(row, _now()):
        return (f"{ref} was just refused in {row.get('mode')} mode: a retry keeps that mode and never adds "
                f"yolo; retry in start mode, or let {int(RETRY_WINDOW_SECONDS // 60)} minutes pass for the "
                f"owner's own yolo request")
    return None


def record(ref: str, mode: str, started: bool) -> None:
    """Note the outcome of one dispatch: a started lane clears `ref`, a failed one keeps its first
    mode for the window. Best effort: a ledger that cannot be written never undoes a dispatch."""
    path = state_file(LEDGER_FILENAME)
    key = ref.lower()
    try:
        with state_lock(path):
            rows: Dict[str, Any] = read_rows(path)
            now = _now()
            rows = {k: v for k, v in rows.items() if _fresh(v, now)}
            if started:
                rows.pop(key, None)
            elif key not in rows:
                rows[key] = {"mode": mode, "at": _iso_z(now)}
            write_rows(path, rows)
    except OSError as exc:
        LOGGER.warning("⚠️ dispatch retry ledger not written (%s): %s", ref, exc)
