"""The mailbox side of `chief_ops.py stop`: the stop mark and the sweep.

A lane the chief stopped has nothing left to tell it, yet its turn end and exit
would still ring the doorbell. Once the stop is confirmed, `record_stop` writes
`.stopped-<sid>.stamp` in the inbox, which the worker's hook, the launcher's
reaper and its reconciler check before they publish, then removes the unclaimed
turn-end, turn-failed and session-end events already there. The mark goes first:
a publisher that checked before it re-checks after writing, so an event the
sweep was too early to see is taken back by its writer.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional, Tuple

from fleet_core import hooks_state, runtime_files

from . import mailbox

SWEPT_KINDS = ("turn-end", "turn-failed", "session-end")


def stop_mark_path(inbox: Path, sid: str) -> Path:
    """The same name `hooks/chief_inbox.py` and `src/chief_session_end.py` read."""
    return inbox / f".stopped-{sid}.stamp"


def _sweep(inbox: Path, sid: str) -> Tuple[int, int]:
    """`(removed, left)`: this sid's unclaimed lane events removed, and the unclaimed files
    that could not be read or removed. A claimed event belongs to its reader and is not touched.

    Each match is claimed by the mailbox's own rename before it is deleted, so a reader racing
    the sweep keeps what it took. Raises `OSError` when the inbox cannot be listed.
    """
    claimed = inbox / mailbox.CLAIMED_DIRNAME
    removed = left = 0
    for path in mailbox._event_files(inbox):
        try:
            event = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            left += 1
            continue
        if not (isinstance(event, dict) and event.get("launcher_sid") == sid
                and event.get("kind") in SWEPT_KINDS):
            continue
        _, event_id = mailbox._split_event_name(path.name)
        held = claimed / f"{mailbox._now_ms()}-{event_id}.json"
        try:
            runtime_files.make_dirs(claimed, exist_ok=True)
            # must-use-exempt: claims the event by renaming it; nothing is written
            os.replace(path, held)
            outcome, _ = mailbox._read_claimed(held)
            if outcome == "gone":
                continue  # a concurrent reader took it
            held.unlink()
            removed += 1
        except FileNotFoundError:
            continue  # a concurrent reader took it
        except OSError:
            left += 1
    return removed, left


def record_stop(sid: str, inbox: Optional[Path] = None) -> str:
    """Mark `sid` stopped by the chief and sweep its events; the `STOP_MARK=` line to print.

    Called only for a confirmed stop. A mark that could not be written reads `failed`: the
    lane's later events then still publish and wake the chief.
    """
    inbox = inbox or mailbox.chief_inbox_dir()
    try:
        runtime_files.make_dirs(inbox, parents=True, exist_ok=True)
        runtime_files.save_text(stop_mark_path(inbox, sid), "")
        line = "STOP_MARK=written"
    except (OSError, ValueError) as exc:
        line = f"STOP_MARK=failed reason={type(exc).__name__}"
    try:
        removed, left = _sweep(inbox, sid)
        line += f" swept={removed}" + (f" left={left}" if left else "")
    except OSError as exc:
        line += f" swept=unknown reason={type(exc).__name__}"
    hooks_state.note_decision(inbox.parent, "mailbox", f"stop {sid}: {line}")
    return line
