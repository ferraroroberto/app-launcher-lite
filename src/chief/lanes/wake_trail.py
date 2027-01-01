"""The lane wake trail: did each lane's turn end reach the chief?

Settings > Diagnostics shows, for each chief-managed lane of the chosen window,
its newest turn ends and what became of each. A lane that sat idle did so for one of two reasons, and the lane's ``cause`` says which:

* **A**: a turn end was never published, so nothing could wake the chief;
* **B**: every turn end was published and the chief handled it, then the lane
  waited on a hold;
* **unknown**: the logs do not settle it, with the reason.

Read-only, from what the hooks, the chief's helpers and the webapp already
write: ``chief-decisions.log`` (events written, turn ends skipped, claims and
acks) and its rolled ``.1``, ``chief-events.log`` (turn ends the reconciler
published because no hook had), ``chief-doorbell.log`` (rings), the turn-end
stamps and the lane marks. A source that is missing or cannot be read makes
whatever rests on it ``unknown``, never a clean result.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.chief.lanes import ring_log
from src.chief_session_end import read_registry
from src.diagnostics_bundle import DECISIONS_LOG_NAME, LOG_DIR, parse_stamp, tail_lines

logger = logging.getLogger(__name__)

DOORBELL_LOG_NAME = "chief-doorbell.log"
EVENTS_LOG_NAME = "chief-events.log"

#: How far back the logs are read, whatever window is shown: a lane's name, or the first half
#: of a turn end that straddles the window's edge, can be logged long before the window opens.
EVIDENCE_HOURS = 24
#: Lanes and turn ends per lane, bounded so the whole card fits one phone screenshot, also in
#: Apple's system font, which wraps a lane one line further than Windows does.
MAX_LANES = 7
MAX_TURNS = 2
#: An unpublished turn end this old was missed: the reconciler publishes a dropped one
#: within 45 s (``src/chief/lanes/reconcile.py``: its grace plus one tick), so two minutes is past it.
MISSED_AFTER_S = 120.0
#: A stamp this much newer than the last logged publish has no log line of its own.
STAMP_SLACK_S = 5.0

#: How much of a session id the webapp's log lines carry (``sid[:8]``).
SHORT_SID = 8

PUBLISHED = "published"
DEBOUNCED = "debounced"
NO_HOOK_LINE = "no hook line"
NOT_WRITTEN = "not written"
UNKNOWN = "unknown"

_SID = r"(?P<sid>[^\s:]+)"
_TURN = r"turn-(?:end|failed)"
_WRITTEN = re.compile(
    rf"mailbox: event written \d+-(?P<id>[^.\s]+)\.json kind=(?P<kind>\S+) lane=(?P<sid>\S+) issue=(?P<ref>\S+)")
_SKIPPED = re.compile(rf"mailbox: {_TURN} for {_SID}: skipped, within \d+s of the last(?: \((?P<since>\d+)s\))?")
_NOT_WRITTEN = re.compile(rf"mailbox: agentStop for {_SID}: not written")
_CLAIMED = re.compile(r"mailbox: claimed \d+ \[(?P<ids>[^\]]*)\]")
_ACKED = re.compile(r"mailbox: acked \d+ \[(?P<ids>[^\]]*)\]")
_STOPPED = re.compile(rf"mailbox: stop {_SID}: STOP_MARK=written")
_MARKED = re.compile(r"lane-mark: marked (?P<sid>\S+) chief-managed for (?P<ref>\S+)")
_RECONCILED = re.compile(rf"chief reconcile: (?P<kind>{_TURN}|session-end) published for (?P<sid>\S+) \((?P<ref>[^)]+)\)")
_REAPED = re.compile(r"chief session-end published for (?P<sid>\S+) \(")
_STAMP_NAME = re.compile(r"^\.(?P<kind>turn-end|session-end)-(?P<sid>.+)\.stamp$")


@dataclass
class Turn:
    """One turn end. ``published_at`` is set once anything published it."""

    at: datetime
    verdict: str
    event_id: Optional[str] = None
    published_at: Optional[datetime] = None
    #: Seconds after the last published turn end, for a debounced one whose line says so.
    since: Optional[int] = None
    ring: Optional[str] = None
    #: Why the newest lost ring failed, or why none was tried, in plain words; ``None`` when
    #: no line says.
    ring_why: Optional[str] = None
    chief: Optional[str] = None


@dataclass
class Lane:
    sid: str
    ref: str = ""
    marked_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    ended_how: str = ""
    stamp_unreadable: bool = False
    turns: List[Turn] = field(default_factory=list)
    #: It has turn ends older than the shown window.
    older_turns: bool = False

    @property
    def last_at(self) -> Optional[datetime]:
        times = [t.at for t in self.turns] + [t for t in (self.marked_at, self.ended_at) if t]
        return max(times, default=None)


@dataclass
class _Log:
    """One log's records since the evidence start; ``ok`` is False when it is missing or unreadable."""

    ok: bool
    records: List[Tuple[datetime, str]] = field(default_factory=list)


def _read_log(paths: Iterable[Path], words: Tuple[str, ...], start: datetime, now: datetime) -> _Log:
    """The records of ``paths`` that hold one of ``words``. The last path is the live log and must
    exist; an earlier one is a rolled copy that may be absent."""
    log = _Log(ok=True)
    paths = list(paths)
    for path in paths:
        try:
            lines = tail_lines(path)
        except FileNotFoundError:
            log.ok = log.ok and path != paths[-1]
            continue
        except OSError as exc:
            logger.warning(f"⚠️ lane wake trail: {path.name} unreadable ({type(exc).__name__})")
            log.ok = False
            continue
        for line in lines:
            if not any(word in line for word in words):
                continue
            at = parse_stamp(line, now)
            if at is not None and start <= at <= now:
                log.records.append((at, line))
    log.records.sort(key=lambda record: record[0])
    return log


def _local(raw: Any) -> Optional[datetime]:
    """An ISO instant as this PC's local time, the clock every log line uses."""
    try:
        return datetime.fromtimestamp(datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp())
    except (ValueError, OSError, OverflowError):
        return None


class _Lanes(Dict[str, Lane]):
    def named(self, sid: str, ref: str = "") -> Lane:
        """The lane ``sid`` names, in full or by the :data:`SHORT_SID` characters the webapp's
        logs keep, whichever of the two was seen first."""
        lane = self.get(sid) or next(
            (v for k, v in self.items() if min(len(k), len(sid)) == SHORT_SID and k[:SHORT_SID] == sid[:SHORT_SID]),
            None)
        if lane is None:
            lane = self[sid] = Lane(sid)
        if ref and not lane.ref:
            lane.ref = ref.removesuffix("#None")
        return lane


def _from_registry(lanes: _Lanes, rows: Dict[str, Any], start: datetime) -> None:
    for sid, row in rows.items():
        row = row if isinstance(row, dict) else {}
        at = _local(row.get("dispatched_at"))
        if at is not None and at >= start:
            ref = f"{row['repo']}#{row.get('number')}" if row.get("repo") else ""
            lanes.named(sid, ref).marked_at = at


def _from_decisions(lanes: _Lanes, log: _Log) -> Tuple[List[Tuple[datetime, List[str]]], Dict[str, datetime]]:
    """Fill the lanes from the hooks' lines; returns the chief's claims and each acked id's time."""
    claims: List[Tuple[datetime, List[str]]] = []
    acked: Dict[str, datetime] = {}
    for at, line in log.records:
        if m := _WRITTEN.search(line):
            lane = lanes.named(m["sid"], m["ref"])
            if m["kind"] == "session-end":
                lane.ended_at, lane.ended_how = at, "the lane ended"
            else:
                lane.turns.append(Turn(at, PUBLISHED, event_id=m["id"], published_at=at))
        elif m := _SKIPPED.search(line):
            since = int(m["since"]) if m["since"] else None
            lanes.named(m["sid"]).turns.append(Turn(at, DEBOUNCED, since=since))
        elif m := _NOT_WRITTEN.search(line):
            lanes.named(m["sid"]).turns.append(Turn(at, NOT_WRITTEN))
        elif m := _CLAIMED.search(line):
            claims.append((at, m["ids"].split()))
        elif m := _ACKED.search(line):
            acked.update({event_id: at for event_id in m["ids"].split()})
        elif m := _STOPPED.search(line):
            lane = lanes.named(m["sid"])
            lane.ended_at, lane.ended_how = at, "the chief stopped the lane"
        elif m := _MARKED.search(line):
            lane = lanes.named(m["sid"], m["ref"])
            lane.marked_at = lane.marked_at or at
    return claims, acked


def _from_events(lanes: _Lanes, log: _Log) -> None:
    """Add what the webapp published because no hook had. A turn end the hook dropped just before
    is that same one, published late."""
    for at, line in log.records:
        if m := _RECONCILED.search(line):
            lane = lanes.named(m["sid"], m["ref"])
            if m["kind"] == "session-end":
                lane.ended_at, lane.ended_how = at, "the lane ended"
                continue
            before = [t for t in lane.turns if t.at <= at]
            dropped = before[-1] if before and before[-1].published_at is None else None
            if dropped and (at - dropped.at).total_seconds() < MISSED_AFTER_S:
                dropped.published_at = at
            else:
                lane.turns.append(Turn(at, NO_HOOK_LINE, published_at=at))
                lane.turns.sort(key=lambda t: t.at)
        elif m := _REAPED.search(line):
            lane = lanes.named(m["sid"])
            lane.ended_at, lane.ended_how = at, "the lane ended"


def _from_stamps(lanes: _Lanes, inbox: Path, start: datetime) -> bool:
    """Check each lane's stamps against its logged publishes; False when the folder cannot be
    listed. A turn-end stamp no line explains is a turn end of unknown fate."""
    try:
        found = [(p, m) for p in inbox.iterdir() if (m := _STAMP_NAME.match(p.name))]
    except OSError as exc:
        logger.warning(f"⚠️ lane wake trail: stamps unreadable ({type(exc).__name__})")
        return False
    for path, name in found:
        sid = name["sid"]
        try:
            at = datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            if sid in lanes:
                lanes[sid].stamp_unreadable = True
            continue
        if at < start:
            continue
        lane = lanes.named(sid)
        if name["kind"] == "session-end":
            lane.ended_at, lane.ended_how = lane.ended_at or at, lane.ended_how or "the lane ended"
            continue
        last = max((t.published_at for t in lane.turns if t.published_at), default=None)
        if last is None or (at - last).total_seconds() > STAMP_SLACK_S:
            lane.turns.append(Turn(at, UNKNOWN))
            lane.turns.sort(key=lambda t: t.at)
    return True


def _keep_window(lanes: _Lanes, start: datetime) -> List[Lane]:
    """The lanes with anything since ``start``, newest first, each cut to its turn ends since then.
    A turn end published late counts from when it was published."""
    for lane in lanes.values():
        shown = [t for t in lane.turns if max(t.at, t.published_at or t.at) >= start]
        lane.older_turns = len(shown) < len(lane.turns)
        lane.turns = shown
    recent = [(lane.last_at, lane) for lane in lanes.values()]
    return [lane for at, lane in sorted(
        ((at, lane) for at, lane in recent if at and (lane.turns or at >= start)),
        key=lambda pair: pair[0], reverse=True)]


def _follow(
    turn: Turn, claims: List[Tuple[datetime, List[str]]], acked: Dict[str, datetime], doorbell: _Log,
    now: datetime,
) -> None:
    """Whether a ring and a chief turn followed a published turn end.

    The reconciler's line names no event id; a claim takes the whole pending batch, so the first
    claim after it is the one that took its event.
    """
    published = turn.published_at
    if published is None:
        return
    if turn.event_id:
        claim = next((c for c in claims if turn.event_id in c[1]), None)
        ids = [turn.event_id]
    else:
        claim = next((c for c in claims if c[0] >= published), None)
        ids = claim[1] if claim else []
    if ids and all(i in acked for i in ids):
        turn.chief = "handled"
    else:
        turn.chief = "claimed" if claim else "none"
    if not doorbell.ok:
        turn.ring = UNKNOWN
        return
    until = claim[0] if claim else now
    rings = [line for at, line in doorbell.records if published <= ring_log.sent_at(at, line) <= until]
    lost = [line for line in rings if ring_log.RING_LOST.search(line)]
    if any(ring_log.RANG.search(line) for line in rings):
        turn.ring = "rang"
    elif lost:
        turn.ring, turn.ring_why = "failed", ring_log.read_why(lost[-1])
    else:
        turn.ring, turn.ring_why = "none", _skipped_why(doorbell, published, until)


def _skipped_why(doorbell: _Log, published: datetime, until: datetime) -> Optional[str]:
    """Why the doorbell held its ring while an event waited, from the newest reason logged
    meanwhile. An unchanged reason is logged again only every ten minutes, so the one
    in force at the publish counts when nothing newer was logged."""
    held: Optional[str] = None
    for at, line in doorbell.records:
        if at > until:
            break
        reason = ring_log.skip_reason(line)
        if reason is None:
            if at < published:
                held = None  # a ring cleared the reason before it
        elif reason not in ring_log.PASSING_SKIPS:
            held = reason
        elif at < published:
            held = None
    return ring_log.plain_skip(held) if held else None


def _quiet_s(lane: Lane, index: int, now: datetime) -> float:
    """Seconds from a turn end to the lane's next one, its end, or now."""
    turn = lane.turns[index]
    if index + 1 < len(lane.turns):
        until = lane.turns[index + 1].at
    else:
        until = lane.ended_at if lane.ended_at and lane.ended_at >= turn.at else now
    return (until - turn.at).total_seconds()


def duration(seconds: float) -> str:
    minutes = int(max(0.0, seconds) // 60)
    if not minutes:
        return f"{int(max(0.0, seconds))}s"
    return f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"


def classify(lane: Lane, now: datetime, *, hooks_known: bool, reconciler_known: bool) -> Tuple[str, str]:
    """``(cause, why)``: ``A``, ``B`` or ``unknown``."""
    if not hooks_known:
        return UNKNOWN, "the hook log or the stamps could not be read"
    if lane.stamp_unreadable:
        return UNKNOWN, "a stamp of this lane could not be read"
    if not lane.turns:
        return UNKNOWN, "no turn end in this window" if lane.older_turns else "no turn end logged yet"
    quiet = [_quiet_s(lane, i, now) for i in range(len(lane.turns))]
    missed = [(quiet[i], t) for i, t in enumerate(lane.turns)
              if t.published_at is None and t.verdict != UNKNOWN]
    if missed:
        longest, turn = max(missed, key=lambda pair: pair[0])
        if longest >= MISSED_AFTER_S:
            return "A", f"turn end {turn.verdict}, not published, quiet {duration(longest)}"
    last = lane.turns[-1]
    if any(t.verdict == UNKNOWN for t in lane.turns):
        return UNKNOWN, "a turn-end stamp has no log line"
    if last.published_at is None and lane.ended_at is None:
        return UNKNOWN, "the last turn end was just dropped and may still be published"
    if not reconciler_known:
        return UNKNOWN, "the webapp's event log could not be read, so a missed turn end would not show"
    published = [t for t in lane.turns if t.published_at is not None]
    if not published:
        return UNKNOWN, "no turn end was published"
    if published[-1].chief != "handled":
        how = "claimed it but has not finished" if published[-1].chief == "claimed" else "has no logged turn for it"
        return UNKNOWN, f"turn end published; the chief {how}"
    return "B", f"published and handled, then quiet {duration(max(quiet))}"


def _turn_row(turn: Turn) -> Dict[str, Any]:
    late = None
    if turn.verdict in (DEBOUNCED, NOT_WRITTEN) and turn.published_at:
        late = int((turn.published_at - turn.at).total_seconds())
    return {
        "at": turn.at.isoformat(timespec="seconds"), "verdict": turn.verdict, "since_s": turn.since,
        "late_s": late, "ring": turn.ring, "ring_why": turn.ring_why, "chief": turn.chief,
    }


def _lane_row(lane: Lane, cause: str, why: str, now: datetime) -> Dict[str, Any]:
    idle = None
    if lane.turns and lane.ended_at is None:
        idle = int((now - lane.turns[-1].at).total_seconds())
    return {
        "lane": lane.ref or lane.sid[:SHORT_SID], "cause": cause, "why": why, "idle_s": idle,
        "ended": lane.ended_how or None,
        "turns": [_turn_row(t) for t in reversed(lane.turns[-MAX_TURNS:])],
        "earlier": max(0, len(lane.turns) - MAX_TURNS),
    }


def build(
    *, inbox: Path, registry: Path, log_dir: Path, minutes: int, now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """The trail over the last ``minutes``: when it was built, ``lanes`` newest first, and the
    ``unreadable`` sources by name."""
    now = now or datetime.now()
    start = now - timedelta(hours=EVIDENCE_HOURS)
    decisions = inbox.parent / DECISIONS_LOG_NAME
    hooks = _read_log([decisions.with_name(DECISIONS_LOG_NAME + ".1"), decisions],
                      ("mailbox: ", "lane-mark: "), start, now)
    events = _read_log([log_dir / EVENTS_LOG_NAME], ("chief reconcile: ", "chief session-end published"), start, now)
    doorbell = _read_log([log_dir / DOORBELL_LOG_NAME], (" rang, ", " ring not delivered", " ring failed", "chief doorbell skip: "), start, now)
    rows = read_registry(registry)

    lanes = _Lanes()
    _from_registry(lanes, rows or {}, start)
    claims, acked = _from_decisions(lanes, hooks)
    _from_events(lanes, events)
    stamps_ok = _from_stamps(lanes, inbox, start)
    newest = _keep_window(lanes, now - timedelta(minutes=minutes))
    out = []
    for lane in newest[:MAX_LANES]:
        for turn in lane.turns:
            _follow(turn, claims, acked, doorbell, now)
        cause, why = classify(lane, now, hooks_known=hooks.ok and stamps_ok, reconciler_known=events.ok)
        out.append(_lane_row(lane, cause, why, now))
    states = {"hook log": hooks.ok, "event log": events.ok, "doorbell log": doorbell.ok,
              "turn-end stamps": stamps_ok, "lane marks": rows is not None}
    return {"built_at": now.isoformat(timespec="seconds"), "minutes": minutes,
            "lanes": out, "more": max(0, len(newest) - MAX_LANES),
            "unreadable": [name for name, ok in states.items() if not ok]}


def build_from_config(cfg: Any, minutes: int) -> Dict[str, Any]:
    """The trail over the paths ``cfg`` names (``WebappConfig``)."""
    return build(inbox=Path(cfg.chief_inbox_dir), registry=Path(cfg.chief_managed_file), log_dir=LOG_DIR,
                 minutes=minutes)
