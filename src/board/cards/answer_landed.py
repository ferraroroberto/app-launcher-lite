"""Whether a chief message the Board sent unconfirmed reached the chief after all.

The chief's terminal gives one verdict when the answer sheet's message is
typed in (:func:`app.webapp.routers.board.board_owner._tell_chief`). A send it did
not confirm is stored ``unconfirmed`` with a record of where it went: the
chief's session id, how long its Copilot event log was then, and the
message's opening. Each Board build reads only what that log gained since
and, when a typed ``user.message`` opens the same way, the job turns
``done``. Nothing here sends anything again.

Copilot writes a typed prompt to its ``events.jsonl`` as a ``user.message``
whose ``data.content`` is the text as typed, newlines and non-ASCII text
included (probed live: a 188,057-character prompt came back whole). A log
that cannot be found or read leaves the job unconfirmed, never done.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.board.cards import answer_jobs
from src.session_view.conversation import copilot_session

logger = logging.getLogger(__name__)

# How much of the message's opening identifies it: past the shared
# "Answers from the Board (n of m):" head, into its first answer line.
PROBE_CHARS = 200
# A send with no log length on record reads at most this much of the log's end.
_TAIL_BYTES = 1024 * 1024
# A cheap byte filter; the parsed record decides.
_USER_MARK = b'"user.message"'

# How far each job's log has been read, so a poll reads only what was appended.
_read_to: Dict[str, int] = {}
_read_lock = threading.Lock()


def probe_text(text: str) -> str:
    """The whitespace-collapsed opening a log record is matched on."""
    return " ".join(str(text or "").split())[:PROBE_CHARS]


def sent_record(session: Dict[str, Any], text: str) -> Dict[str, Any]:
    """What an unconfirmed send keeps, for :func:`refresh` to look for later.

    ``log_size`` is ``None`` when the chief's event log could not be found or
    read now, and then a later look reads the log's last megabyte.
    """
    log = copilot_session.event_log(session)
    size: Optional[int] = None
    if log is not None:
        try:
            size = log.stat().st_size
        except OSError:
            size = None
    return {"sid": str(session.get("session_id") or ""), "log_size": size, "probe": probe_text(text)}


def _typed_match(line: bytes, probe: str) -> bool:
    try:
        event = json.loads(line)
    except ValueError:
        return False
    if not isinstance(event, dict) or event.get("type") != "user.message":
        return False
    data = event.get("data")
    if not isinstance(data, dict) or data.get("source"):
        return False
    return probe_text(data.get("content") or "").startswith(probe)


def _seen_in_log(key: str, log: Path, sent: Dict[str, Any]) -> bool:
    """Whether ``log`` gained a typed prompt opening with the send's probe."""
    probe = sent.get("probe") or ""
    if not probe:
        return False
    try:
        size = log.stat().st_size
        with _read_lock:
            start = _read_to.get(key)
        if start is None:
            recorded = sent.get("log_size")
            start = recorded if isinstance(recorded, int) else max(0, size - _TAIL_BYTES)
        if size < start:
            start = 0  # a shorter log is a rewritten one
        with open(log, "rb") as fh:
            fh.seek(start)
            chunk = fh.read(size - start)
    except OSError as exc:
        logger.info("ℹ️ chief log for answer %s not readable: %s", key[:8], exc)
        return False
    # Only whole lines count; a line still being written is read next time.
    end = chunk.rfind(b"\n") + 1
    with _read_lock:
        _read_to[key] = start + end
    return any(_USER_MARK in line and _typed_match(line, probe) for line in chunk[:end].splitlines())


def refresh(live: Optional[List[Dict[str, Any]]], path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Every job as the page reads it, after marking done each unconfirmed
    chief message the chief's log now shows.

    ``live`` is the session-host's list; ``None`` (unreadable) skips the look.
    Blocking file IO.
    """
    jobs = [j for j in answer_jobs.raw_jobs(path) if j["kind"] in answer_jobs.BOARD_KINDS]
    waiting = [
        j for j in jobs
        if j["kind"] == answer_jobs.CHIEF_SEND and j["state"] == answer_jobs.UNCONFIRMED
        and isinstance(j.get("sent"), dict)
    ]
    if not waiting or live is None:
        return [answer_jobs.public(j) for j in jobs]
    by_sid = {str(s.get("session_id") or ""): s for s in live}
    landed = False
    for job in waiting:
        session = by_sid.get(job["sent"].get("sid") or "")
        log = copilot_session.event_log(session) if session else None
        if log is None or not _seen_in_log(job["key"], log, job["sent"]):
            continue
        answer_jobs.update(job["key"], answer_jobs.DONE, detail="the chief's log shows it arrived", path=path)
        with _read_lock:
            _read_to.pop(job["key"], None)
        logger.info("ℹ️ Board answer %s: the chief's log shows the unconfirmed message arrived", job["key"][:8])
        landed = True
    return answer_jobs.snapshot(path) if landed else [answer_jobs.public(j) for j in jobs]
