"""When each Team OS skill was last launched from this app.

Written at each skill launch and read for the row's "last launched" line and its
place in the order. It says when this app started the skill, never when the
skill was last talked to: Lite keeps no conversation index to read that from, so
a skill started in a terminal outside the app does not show here. Lives in
``<runtime data>/team-os-last-launched.json`` as ``{skill id: epoch seconds}``.
A missing or corrupt file reads as nothing launched yet; a failed write raises
:class:`OSError` to the caller.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Dict, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.runtime_data import runtime_data_dir

logger = logging.getLogger(__name__)

FILE_NAME = "team-os-last-launched.json"
# Set by tests (tests/conftest.py); ``None`` is the runtime-data file.
STORE_FILE: Optional[Path] = None
# A skill removed from disk leaves its entry behind, so the file keeps only the newest.
MAX_ENTRIES = 500

_lock = threading.Lock()


def store_path() -> Path:
    """Where the ledger lives, resolved per call."""
    return STORE_FILE or runtime_data_dir("app-launcher-lite") / FILE_NAME


def _clean(rows: object) -> Dict[str, float]:
    if not isinstance(rows, dict):
        return {}
    return {
        str(k): float(v) for k, v in rows.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }


def read_last_launched() -> Dict[str, float]:
    """``{skill id: epoch seconds}`` for every skill launched so far."""
    return _clean(read_json_or(store_path(), {}, "team os launch ledger", expect=dict))


def record_launch(skill_id: str, now: Optional[float] = None) -> None:
    """Stamp ``skill_id`` as launched ``now``."""
    target = store_path()
    with _lock:
        rows = _clean(read_json_or(target, {}, "team os launch ledger", expect=dict))
        rows[skill_id] = now if now is not None else time.time()
        newest = sorted(rows.items(), key=lambda kv: kv[1], reverse=True)[:MAX_ENTRIES]
        runtime_files.make_dirs(target.parent)
        atomic_write_json(target, dict(newest))
    logger.info("ℹ️ team os launch recorded: %s", skill_id)
