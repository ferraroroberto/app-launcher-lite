"""The Copilot conversation each Team OS skill was last launched into.

A skill launch picks the Copilot session id itself (``--session-id``) and records
it here, so "Resume last" reopens that exact conversation with ``--resume <id>``
instead of guessing from a folder and a time. It is the conversation the launch
created: a ``/resume`` or ``/clear`` typed inside the session can move the work
to another id, and this keeps pointing at the launch's own. Lives in
``<runtime data>/team-os-last-session.json`` as
``{skill key: {"session_id": uuid, "at": epoch seconds}}``. A missing or corrupt
file reads as nothing recorded; a failed write raises :class:`OSError`.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.chief.copilot_state import copilot_home
from src.runtime_data import runtime_data_dir

logger = logging.getLogger(__name__)

FILE_NAME = "team-os-last-session.json"
# Set by tests (tests/conftest.py); ``None`` is the runtime-data file.
STORE_FILE: Optional[Path] = None
# A skill removed from disk leaves its entry behind, so the file keeps only the newest.
MAX_ENTRIES = 500

# What a recorded conversation can be: its log is on this PC, is not, or the
# check itself failed (never folded into either answer).
RESUMABLE = "resumable"
GONE = "gone"
UNKNOWN = "unknown"
NONE = "none"

_lock = threading.Lock()


def store_path() -> Path:
    """Where the record lives, resolved per call."""
    return STORE_FILE or runtime_data_dir("app-launcher-lite") / FILE_NAME


def new_session_id() -> str:
    """A fresh Copilot session id for one launch."""
    return str(uuid.uuid4())


def _valid_id(raw: object) -> Optional[str]:
    """``raw`` as a canonical uuid string, or ``None``: it is joined onto a path and a command line."""
    if not isinstance(raw, str):
        return None
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        return None


def _clean(rows: object) -> Dict[str, Dict[str, Any]]:
    if not isinstance(rows, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for key, row in rows.items():
        if not isinstance(row, dict):
            continue
        session_id = _valid_id(row.get("session_id"))
        at = row.get("at")
        if session_id and isinstance(at, (int, float)) and not isinstance(at, bool):
            out[str(key)] = {"session_id": session_id, "at": float(at)}
    return out


def read_all() -> Dict[str, Dict[str, Any]]:
    """Every skill's recorded conversation, by skill key."""
    return _clean(read_json_or(store_path(), {}, "team os last session", expect=dict))


def record(skill_key: str, session_id: str, now: Optional[float] = None) -> None:
    """Remember ``session_id`` as ``skill_key``'s latest conversation."""
    target = store_path()
    with _lock:
        rows = _clean(read_json_or(target, {}, "team os last session", expect=dict))
        rows[skill_key] = {"session_id": session_id, "at": now if now is not None else time.time()}
        newest = sorted(rows.items(), key=lambda kv: kv[1]["at"], reverse=True)[:MAX_ENTRIES]
        runtime_files.make_dirs(target.parent)
        atomic_write_json(target, dict(newest))
    logger.info("ℹ️ team os last session recorded: %s", skill_key)


def log_state(session_id: str) -> str:
    """Whether Copilot still keeps ``session_id``'s event log on this PC.

    ``resumable`` when ``session-state/<id>/events.jsonl`` is there, ``gone``
    when it is not, ``unknown`` when the folder cannot be read. Copilot
    resumes an id whose session has no prompt yet, so the file alone decides.
    """
    log = copilot_home() / "session-state" / session_id / "events.jsonl"
    try:
        log.stat()
    except (FileNotFoundError, NotADirectoryError):
        return GONE
    except OSError as exc:
        logger.warning("⚠️ team os last session: %s unreadable: %s", session_id, exc.__class__.__name__)
        return UNKNOWN
    return RESUMABLE


def resolve(skill_key: str, rows: Optional[Dict[str, Dict[str, Any]]] = None) -> tuple[str, str]:
    """``(state, session id)`` for one skill; the id is empty when nothing is recorded."""
    row = (read_all() if rows is None else rows).get(skill_key)
    if row is None:
        return NONE, ""
    return log_state(row["session_id"]), row["session_id"]
