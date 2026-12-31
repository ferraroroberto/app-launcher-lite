"""Compact a session, wait for the compaction to finish, then quit it.

The wait runs here, not in the page: a phone that locks mid-compaction must not
leave the quit undone.

The finish is read from the session's event log: Copilot appends
``session.compaction_complete`` when a compaction ends, with ``trigger``
``manual`` for a typed ``/compact``.

Every outcome but a recorded success leaves the session running. State is held
in memory: a webapp restart drops the wait, which also leaves the session
running.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from app.webapp.route_pools import SESSION_FILES, run_on
from src.transcript_flavors.copilot_turn import event_owner

logger = logging.getLogger(__name__)

COMPACTING = "compacting"
QUITTING = "quitting"
FAILED = "failed"

FINISHED = "finished"

# A compaction takes under a minute; the bound also covers a turn already
# running, which the command waits behind.
TIMEOUT_S = 600.0
POLL_S = 2.0
# How long a failure stays on the row, so a page that was asleep still says it.
FAILED_TTL_S = 600.0


class NotSubmitted(Exception):
    """``/compact`` reached the input box and no Enter followed."""


_entries: Dict[str, Dict[str, Any]] = {}
_tasks: Dict[str, "asyncio.Task[None]"] = {}


def status(sid: str) -> Optional[Dict[str, Any]]:
    """``{state, reason, at}`` for one session's row, else ``None``."""
    entry = _entries.get(sid)
    if entry and entry["state"] == FAILED and time.time() - entry["at"] > FAILED_TTL_S:
        del _entries[sid]
        return None
    return entry


def in_flight(sid: str) -> bool:
    entry = status(sid)
    return entry is not None and entry["state"] != FAILED


def _set(sid: str, state: str, reason: str = "") -> None:
    _entries[sid] = {"state": state, "reason": reason, "at": time.time()}


def compaction_outcome(line: bytes) -> Optional[Tuple[str, str]]:
    """``(FINISHED|FAILED, reason)`` when one event-log line settles the wait."""
    if b"session.compaction_complete" not in line:
        return None
    try:
        event = json.loads(line)
    except ValueError:
        return None
    if not isinstance(event, dict) or event.get("type") != "session.compaction_complete":
        return None
    data = event.get("data")
    # A sub-agent's compaction, or an automatic one of a turn still running, is
    # not the one asked for.
    if not isinstance(data, dict) or event_owner(event) or data.get("trigger") != "manual":
        return None
    outcome = data.get("outcome")
    if data.get("success") is True and outcome in (None, "applied"):
        return FINISHED, ""
    reason = next(
        (str(data[key]) for key in ("error", "failureReason", "outcomeReason", "outcome")
         if data.get(key)),
        "the compaction did not succeed",
    )
    return FAILED, reason.strip()[:200]


def _read_new(path: Path, offset: int) -> Tuple[Optional[Tuple[str, str]], int]:
    """The outcome in the whole lines appended past ``offset``, and the new offset."""
    with path.open("rb") as fh:
        fh.seek(offset)
        data = fh.read()
    end = data.rfind(b"\n") + 1
    for line in data[:end].splitlines():
        outcome = compaction_outcome(line)
        if outcome:
            return outcome, offset + end
    return None, offset + end


async def _wait_then_quit(
    sid: str,
    event_log: Path,
    offset: int,
    alive: Callable[[], Awaitable[bool]],
    quit_session: Callable[[], Awaitable[Any]],
    timeout_s: float,
    poll_s: float,
) -> None:
    deadline = time.monotonic() + timeout_s
    try:
        while True:
            # Stopped by hand, or gone on its own: nothing left to quit or report.
            if not await alive():
                _entries.pop(sid, None)
                return
            try:
                outcome, offset = await run_on(SESSION_FILES, _read_new, event_log, offset)
            except OSError as exc:
                logger.warning("⚠️ compact and quit %s: event log unreadable: %s", sid[:8], exc)
                outcome = None
            if outcome:
                break
            if time.monotonic() >= deadline:
                outcome = FAILED, f"no sign it finished within {int(timeout_s // 60)} minutes"
                break
            await asyncio.sleep(poll_s)
        verdict, reason = outcome
        if verdict == FAILED:
            logger.warning("⚠️ compact and quit %s: %s; left running", sid[:8], reason)
            _set(sid, FAILED, reason)
            return
        _set(sid, QUITTING)
        logger.info("ℹ️ compact and quit %s: compacted, quitting", sid[:8])
        await quit_session()
        _entries.pop(sid, None)
    except Exception as exc:  # noqa: BLE001 - a background task must report, not vanish
        logger.warning("⚠️ compact and quit %s failed; left as it is: %s", sid[:8], exc)
        _set(sid, FAILED, "compacted, but the stop failed"
             if _entries.get(sid, {}).get("state") == QUITTING else "the wait failed, see the log")
    finally:
        _tasks.pop(sid, None)


async def start(
    sid: str,
    event_log: Path,
    *,
    send_compact: Callable[[], Awaitable[Dict[str, Any]]],
    alive: Callable[[], Awaitable[bool]],
    quit_session: Callable[[], Awaitable[Any]],
    timeout_s: float = TIMEOUT_S,
    poll_s: float = POLL_S,
) -> "asyncio.Task[None]":
    """Send ``/compact`` and start the wait. A refused send raises and starts nothing.

    The caller checks :func:`in_flight` first, with no ``await`` in between.
    """
    _set(sid, COMPACTING)
    try:
        # Measured before the send, so no finish can land ahead of the offset.
        offset = (await run_on(SESSION_FILES, event_log.stat)).st_size
        verdict = await send_compact()
        if verdict.get("submit_state") == "not_submitted":
            raise NotSubmitted()
    except BaseException:
        _entries.pop(sid, None)
        raise
    task = asyncio.create_task(
        _wait_then_quit(sid, event_log, offset, alive, quit_session, timeout_s, poll_s))
    _tasks[sid] = task
    return task
