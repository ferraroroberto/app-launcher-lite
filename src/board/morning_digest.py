"""The Board's morning digest: what happened overnight, once a day.

The card is offered from :data:`MORNING_HOUR` local time on, when something
happened between :data:`NIGHT_HOUR` the evening before and that hour, until it
is read (Dismiss, or the answer sheet submitted). This module decides that and
lists, since the evening, the chief journal's merged and failed entries and the
Jobs whose latest run failed. The card's other counts (red pipelines, running
sessions, what waits on the owner) are drawn by the client from the same Board
payload as the lists they link to, so a count cannot disagree with its list.

"Read" is kept here, once per machine, so every device agrees:
``webapp/board-digest-read.json``, gitignored, atomically replaced. It is
separate from the journal card's "last look" (:mod:`src.chief.planning.journal`).

Degradation contract: a journal or a Job's run history that cannot be read is
``unknown`` with its reason, never an empty night, so the card is still offered
and says so. No journal file is a known answer: nothing happened. A missing or
corrupt read stamp means not read.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from src import board, runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.board.cards.attention_state import AttentionState
from src.board.live.state import parse_iso
from src.chief.planning import journal as chief_journal

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
READ_FILE = PROJECT_ROOT / "webapp" / "board-digest-read.json"

#: The local hour the day's card appears, and the night it reports ends.
MORNING_HOUR = 5
#: The local hour of the evening before at which the night starts.
NIGHT_HOUR = 22

MERGED = "merged"
FAILED = "failed"
#: The journal kinds that make a night one worth reporting. The others are the
#: owner's own doing (``answered``, ``filed``) or bookkeeping.
_ACTIVITY_KINDS = frozenset({MERGED, FAILED, "dispatched", "asked"})

_lock = threading.Lock()


def _utc_stamp(moment: datetime) -> str:
    """The journal's own timestamp shape, so stamps compare as text."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local(moment: Optional[datetime]) -> datetime:
    return (moment or datetime.now(timezone.utc)).astimezone()


def _at_hour(day: datetime, hour: int) -> datetime:
    """``hour``:00 on ``day``'s local date, with that moment's own UTC offset."""
    return datetime.combine(day.date(), time(hour)).astimezone()


def read_at(path: Optional[Path] = None) -> str:
    """When the card was last read, ``""`` for never or an unreadable record."""
    raw = read_json_or(Path(path or READ_FILE), {}, "board digest read stamp", expect=dict)
    at = raw.get("at")
    return at if isinstance(at, str) else ""


def record_read(now: Optional[datetime] = None, path: Optional[Path] = None) -> str:
    """Stamp the card as read and return the stamp.

    Raises :class:`OSError` when the file can't be written.
    """
    at = _utc_stamp(_local(now))
    target = Path(path or READ_FILE)
    with _lock:
        runtime_files.make_dirs(target.parent)
        atomic_write_json(target, {"at": at})
    logger.info("ℹ️ Board morning digest read: %s", at)
    return at


def _one_per_ref(entries: Iterable[Mapping[str, Any]], kind: str) -> List[Dict[str, Any]]:
    """``entries`` of ``kind``, newest first, one per ``ref``: an issue restated
    is still one merge. An entry with no ref stands for itself."""
    seen: set[str] = set()
    out: List[Dict[str, Any]] = []
    for entry in entries:
        if entry["kind"] != kind or entry["ref"] in seen:
            continue
        if entry["ref"]:
            seen.add(entry["ref"])
        out.append({key: entry[key] for key in ("ts", "ref", "text", "ref_url")})
    return out


def _night_jobs(now: datetime, start: datetime, end: datetime) -> Tuple[Dict[str, Any], bool]:
    """The Jobs whose latest run failed since ``start``, by the Board's own
    attention rules (a dismissed or deferred run is none), newest first, and
    whether they make the night one worth reporting.

    ``reason`` names the Jobs whose outcome is not known: it is said beside the
    count, never counted as a failure or as a pass.
    """
    cards = board.jobs_attention(now=now, since=start)
    failed = [
        {"job_id": c["job_id"], "name": c["job_name"], "ts": c["finished_at"]}
        for c in cards if c["state"] == AttentionState.FAILED
    ]
    gaps = []
    for state, words in (
        (AttentionState.UNREADABLE, "run history unreadable"),
        (AttentionState.UNCONFIRMED, "run not confirmed"),
    ):
        count = sum(1 for c in cards if c["state"] == state)
        if count:
            gaps.append(f"{count} {words}")
    failed.sort(key=lambda job: job["ts"], reverse=True)
    ran = (AttentionState.FAILED, AttentionState.UNCONFIRMED)
    notable = any(
        c["state"] == AttentionState.UNREADABLE
        or (c["state"] in ran and parse_iso(c["finished_at"]) < end)
        for c in cards
    )
    return {"failed": failed, "reason": ", ".join(gaps)}, notable


def _went_red(cards: Iterable[Mapping[str, Any]], now: datetime, start: datetime, end: datetime) -> bool:
    """Whether any red pipeline card's streak began inside the night."""
    for card in cards:
        age = card.get("age_seconds")
        if card.get("kind") != "ci" or card.get("state") != AttentionState.FAILED or age is None:
            continue
        if start <= now - timedelta(seconds=age) < end:
            return True
    return False


def build(
    plan_file: Path,
    other_cards: Iterable[Mapping[str, Any]],
    gitlab_group: str = "",
    *,
    gitlab_host: str = "",
    now: Optional[datetime] = None,
    read_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """The Board payload's ``digest`` section.

    ``{"show": False}`` before the morning hour and once read. Else ``{"show",
    "morning", "journal": {"state", "reason", "merged", "failed"}, "jobs":
    {"reason", "failed"}}``, where ``morning`` is the local date the card is
    for, ``journal.state`` is ``ok`` or ``unknown``, and the lists run from the
    evening before up to ``now``. ``show`` is false after a night with nothing
    in it. ``other_cards`` are the Board's MRs and jobs cards, read for a
    pipeline that turned red.
    """
    moment = _local(now)
    morning = _at_hour(moment, MORNING_HOUR)
    night_end = _utc_stamp(morning)
    if moment < morning or read_at(read_path) >= night_end:
        return {"show": False}
    start = _at_hour(moment - timedelta(days=1), NIGHT_HOUR)
    state, entries = chief_journal.read_entries(
        chief_journal.journal_path(plan_file), gitlab_group, gitlab_host)
    unknown = state == chief_journal.UNREADABLE
    since = _utc_stamp(start)
    recent = [e for e in entries if e["ts"] >= since]
    jobs, jobs_notable = _night_jobs(moment, start, morning)
    happened = (
        unknown
        or any(e["kind"] in _ACTIVITY_KINDS and e["ts"] < night_end for e in recent)
        or jobs_notable
        or _went_red(other_cards, moment, start, morning)
    )
    return {
        "show": happened,
        "morning": moment.date().isoformat(),
        "journal": {
            "state": "unknown" if unknown else "ok",
            "reason": "chief journal unreadable" if unknown else "",
            MERGED: _one_per_ref(recent, MERGED),
            FAILED: _one_per_ref(recent, FAILED),
        },
        "jobs": jobs,
    }
