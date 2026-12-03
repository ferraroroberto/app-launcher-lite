"""The hold an `--owner-asked` lane at worker cap 0 takes before its start is posted.

The cap-0 rail counts the chief lanes the Board lists. A lane just started, or one whose
start went unconfirmed, may not be listed yet, so without this a second owner-asked dispatch
counts zero lanes and starts. The hold is one row in `chief-owner-asked.json`, checked and
taken under one lock. It holds for `HOLD_SECONDS` unless the launcher rejected the start, the
Board lists the lane (the live-lane count then answers) or the chief stopped it.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

from active_issue import state_file, state_lock, write_rows

from . import lite_stop, mailbox

HOLD_FILENAME = "chief-owner-asked.json"
# As long as the start POST may run (`DISPATCH_TIMEOUT`), so the hold outlives a start still in flight.
HOLD_SECONDS = 120

_UNCONFIRMED = "worker cap 0: live chief lanes not confirmed"


def _listed(columns: Dict[str, Any], sid: str) -> bool:
    return any(str(card.get("session_id") or "") == sid
               for column in ("claude_turn", "your_turn", "other")
               for card in columns.get(column) or [])


def _pending(path: Path, columns: Dict[str, Any]) -> Optional[str]:
    """Why the earlier owner-asked lane still holds the one slot, else None.
    A hold that cannot be read is a refusal, never "no hold"."""
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
        if row == {}:
            return None
        age = time.time() - float(row["at"])
        ref, sid = str(row["ref"]), row["sid"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"{_UNCONFIRMED}: {path.name} unreadable ({type(exc).__name__})"
    if age >= HOLD_SECONDS:
        return None
    if sid and (_listed(columns, sid) or lite_stop.stop_mark_path(mailbox.chief_inbox_dir(), sid).exists()):
        return None
    who = f"session {sid[:8]}" if sid else "session not confirmed"
    return (f"worker cap 0 allows one owner-asked lane at a time: {ref} ({who}) was started "
            f"{max(int(age), 0)}s ago and the Board does not list it yet; retry in {int(HOLD_SECONDS - age) + 1}s")


def _write(path: Path, ref: str, sid: Optional[str]) -> None:
    write_rows(path, {"at": time.time(), "ref": ref, "sid": sid})


def take(columns: Dict[str, Any], ref: str) -> Optional[str]:
    """Take the hold for `ref`, or the reason it cannot be taken."""
    path = state_file(HOLD_FILENAME)
    try:
        with state_lock(path):
            refusal = _pending(path, columns)
            if refusal is None:
                _write(path, ref, None)
    except OSError as exc:
        return f"{_UNCONFIRMED}: {path.name} not writable ({type(exc).__name__})"
    return refusal


def keep(ref: str, sid: Optional[str]) -> None:
    """Restart the hold once the start answered: `sid` names the lane, None an unconfirmed start.
    A failed write leaves the row `take` made, which names no session and so holds on."""
    path = state_file(HOLD_FILENAME)
    try:
        with state_lock(path):
            _write(path, ref, sid)
    except OSError:
        pass


def release() -> None:
    """Drop the hold: the launcher rejected the start, so nothing was spawned.
    A failed write only leaves the hold to run out."""
    path = state_file(HOLD_FILENAME)
    try:
        with state_lock(path):
            write_rows(path, {})
    except OSError:
        pass
