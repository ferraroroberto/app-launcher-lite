"""What Lite remembers per project, kept in the runtime data root and never in either repo.

The last publish, ``{project: {personal_sha, team_sha, published_at, pr_url}}``, written
when Lite sees it merge; ``team_sha`` is the team main it left behind, so a
later team commit on top of it is a team-side change. ``sent_sha`` in the same
row is the personal commit of the last publish that was sent, merged or not,
and is where the next PR text starts: a request merged later on the forge is
never seen by Lite. ``pushes`` lists the last pushed requests as
``{personal_sha, commit, tree}``: a team-main commit that is one of them, merged
one, or carries one's tree is Lite's request merged on the forge, and is
recorded as the last publish when a check sees it. An unreadable file reads as empty: the next publish then
treats every team commit as unknown and asks for the second confirmation, which
is the safe side.

The same row keeps ``overrides``, one ``{at, findings, commit}`` per publish the
owner sent over the privacy scan's findings: a time, a count and the pushed
commit, never what matched.

The last status row, ``{project: {link, row}}``, in a file of its own: a cache
the list shows until a fresh check replaces it. It holds a hash of the link and
the row's state, counts and time, never a file's content, a term or a git
message. An unreadable or unwritable file only means the row is checked again.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from src import runtime_files
from src._json_io import read_json_or
from src.runtime_data import runtime_data_dir

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
# Pushed requests remembered per project: more than are ever open at once, so a
# late hand merge on the forge is still recognised as Lite's.
MAX_PUSHES = 20


def state_file() -> Path:
    return runtime_data_dir("app-launcher-lite") / "team-mirror-state.json"


def status_file() -> Path:
    return runtime_data_dir("app-launcher-lite") / "team-mirror-status.json"


def _read(path: Path) -> Dict[str, Any]:
    return read_json_or(path, {}, "team mirror state", expect=dict)


def _write(target: Path, data: Dict[str, Any]) -> None:
    runtime_files.make_dirs(target.parent)
    tmp = target.with_suffix(".tmp")
    runtime_files.save_text(tmp, json.dumps(data, indent=2, sort_keys=True))
    runtime_files.replace(tmp, target)


def last_publish(project: str, path: Optional[Path] = None) -> Dict[str, Any]:
    row = _read(path or state_file()).get(project)
    return row if isinstance(row, dict) else {}


def _update_row(project: str, path: Optional[Path], change: Callable[[Dict[str, Any]], Dict[str, Any]]) -> None:
    """Replace ``project``'s row with what ``change`` makes of it."""
    target = path or state_file()
    with _LOCK:
        data = _read(target)
        row = data.get(project)
        data[project] = change(row if isinstance(row, dict) else {})
        _write(target, data)


def record_publish(project: str, row: Dict[str, Any], path: Optional[Path] = None) -> None:
    kept = ("overrides", "sent_sha", "pushes")  # written at the push, so a merge must not drop them
    _update_row(project, path, lambda before: {**row, **{k: before[k] for k in kept if before.get(k)}})
    logger.info("✅ team mirror: recorded the publish of %s", project)


def record_sent(project: str, personal_sha: str, path: Optional[Path] = None, *,
                commit: str = "", tree: str = "") -> None:
    """Where the next PR text starts, and the pushed commit and tree that tell Lite's merge on the forge apart."""
    def change(row: Dict[str, Any]) -> Dict[str, Any]:
        pushes = [p for p in row.get("pushes") or [] if isinstance(p, dict)]
        if commit:
            pushes = [*pushes, {"personal_sha": personal_sha, "commit": commit, "tree": tree}][-MAX_PUSHES:]
        return {**row, "sent_sha": personal_sha, **({"pushes": pushes} if pushes else {})}

    _update_row(project, path, change)
    logger.info("ℹ️ team mirror: %s: the next PR text starts at %s", project, personal_sha[:12])


def record_override(project: str, entry: Dict[str, Any], path: Optional[Path] = None) -> None:
    _update_row(project, path, lambda row: {**row, "overrides": [*(row.get("overrides") or []), entry]})


def saved_status(project: str, path: Optional[Path] = None) -> Dict[str, Any]:
    # Under the lock: Windows refuses to replace a file another thread holds open.
    with _LOCK:
        entry = _read(path or status_file()).get(project)
    return entry if isinstance(entry, dict) else {}


def save_status(project: str, entry: Optional[Dict[str, Any]], path: Optional[Path] = None) -> None:
    """Keep ``project``'s last status row; None drops it. A failed write is logged, never raised."""
    target = path or status_file()
    try:
        with _LOCK:
            data = _read(target)
            if entry is None and project not in data:
                return
            if entry is None:
                del data[project]
            else:
                data[project] = entry
            _write(target, data)
    except OSError as exc:
        logger.warning("⚠️ team mirror: the status of %s was not saved (%s)", project, exc.__class__.__name__)
