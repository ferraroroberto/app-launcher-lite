"""The per-repo hold every chief dispatch takes before it reads the Board's repo occupancy.

The dispatch paths (`chief_ops.py dispatch`, `drain`, and `autopilot`, which the launcher's
chief tick runs) are separate processes. Each one reads occupancy and then posts the start, and
the new lane is not on the Board until the launcher spawns it. Two callers whose reads fall
inside that window would both see a free repo and start two lanes for one issue. The hold closes
the window: one row per repo in `chief-dispatch-holds.json`, checked and taken under one lock
before the occupancy read, and kept until the Board lists the new lane.

The lock covers only the read-check-write. A row that is never released runs out by age; a
crashed caller may have sent its start already, so its row is never reclaimed early.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from active_issue import state_file, state_lock, write_rows

from . import lite_stop, mailbox

LOGGER = logging.getLogger(__name__)

HOLD_FILENAME = "chief-dispatch-holds.json"
# Twice the 120 s a start POST may run, so a hold outlives a start that is still in flight.
HOLD_SECONDS = 240
# How long a dispatch waits for the Board to list its new lane before it leaves the hold to run
# out. The launcher spawns the terminal before answering, so the first read usually lists it.
LIST_WAIT_SECONDS = 20.0
LIST_POLL_SECONDS = 2.0

SKIP_LINE = "DISPATCH=skipped reason=repo-dispatch-in-flight"
_BUSY = "repo busy:"


@dataclass
class Spawn:
    """What a held dispatch learned: `possible` is False only when no lane can have started."""

    possible: bool = False
    sid: Optional[str] = None


def _rows(path: Path) -> Dict[str, Any]:
    """The hold file's rows, `{}` when absent; OSError or ValueError when it cannot be read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def _pending(row: Any, now: float) -> Optional[str]:
    """Why `row` still holds its repo, else None; ValueError for a row that cannot be read."""
    try:
        age = now - float(row["at"])
        ref, sid = str(row["ref"]), row.get("sid")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"malformed hold row ({type(exc).__name__})") from exc
    if age >= HOLD_SECONDS:
        return None
    if sid and lite_stop.stop_mark_path(mailbox.chief_inbox_dir(), str(sid)).exists():
        return None
    who = f"session {str(sid)[:8]}" if sid else "session not confirmed yet"
    return (f"{ref} ({who}) was started {max(int(age), 0)}s ago and the Board does not list it yet; "
            f"retry in {int(HOLD_SECONDS - age) + 1}s")


def take(repo: str, ref: str, token: str) -> Optional[str]:
    """Take `repo`'s hold for `ref` under this dispatch's `token`, or why the dispatch must not go
    on. A hold file that cannot be read or written is a refusal, never a free repo."""
    path = state_file(HOLD_FILENAME)
    key = repo.lower()
    try:
        with state_lock(path):
            rows = _rows(path)
            now = time.time()
            busy = _pending(rows[key], now) if key in rows else None
            if busy is not None:
                return f"{_BUSY} another dispatch for {repo} is in flight: {busy}"
            rows[key] = {"at": now, "ref": ref, "sid": None, "token": token}
            write_rows(path, rows)
    except (OSError, ValueError) as exc:
        return f"repo dispatch hold not confirmed: {path.name} ({type(exc).__name__}: {exc})"
    return None


def is_busy_refusal(reason: str) -> bool:
    """Whether a `take` refusal is another dispatch in flight, not an unreadable hold."""
    return reason.startswith(_BUSY)


def _rewrite(repo: str, token: str, row: Optional[Dict[str, Any]]) -> None:
    """Replace or drop this dispatch's own row; one another dispatch has since taken is left."""
    path = state_file(HOLD_FILENAME)
    key = repo.lower()
    try:
        with state_lock(path):
            rows = _rows(path)
            current = rows.get(key)
            if not isinstance(current, dict) or current.get("token") != token:
                return
            if row is None:
                rows.pop(key)
            else:
                rows[key] = row
            write_rows(path, rows)
    except (OSError, ValueError) as exc:
        # The row stays and runs out by age: a skip too long, never a second lane.
        LOGGER.warning("⚠️ chief repo hold: %s not updated (%s)", path.name, type(exc).__name__)


def settle(repo: str, ref: str, token: str, spawn: Spawn,
           is_listed: Callable[[str], Optional[bool]]) -> None:
    """After a held dispatch: release when nothing can have started or the Board lists the lane,
    else keep the hold. `is_listed(sid)` answers None when the Board was not read."""
    if not spawn.possible:
        _rewrite(repo, token, None)
        return
    _rewrite(repo, token, {"at": time.time(), "ref": ref, "sid": spawn.sid, "token": token})
    if spawn.sid is None:
        print(f"REPO_HOLD=kept reason=start-unconfirmed seconds={HOLD_SECONDS}")
        return
    deadline = time.monotonic() + LIST_WAIT_SECONDS
    while not is_listed(spawn.sid):
        if time.monotonic() >= deadline:
            print(f"REPO_HOLD=kept reason=lane-not-on-board-after-{int(LIST_WAIT_SECONDS)}s "
                  f"seconds={HOLD_SECONDS}")
            return
        time.sleep(LIST_POLL_SECONDS)
    _rewrite(repo, token, None)
