"""The launcher's fallback wake for the chief.

The doorbell (:mod:`app.webapp.chief_doorbell`) rings an idle chief as soon as
its mailbox fills. When it misses or holds off (the switch is off, or the
chief's input line reads as unknown), nothing else wakes the Copilot chief: it
arms no background waiter of its own. This is the backup. With
``chief_fallback_minutes`` at N (0 = off) it rings the chief once, through the
doorbell's line and its ring path, when either holds:

* ``mailbox``: the oldest pending mailbox event has waited N minutes;
* ``lane-idle``: a chief-managed lane has sat idle at a turn end for N
  minutes (terminal silent, no newer turn-end event published for it). The
  doorbell is turn-based, so a lane the chief steered into a wait on something
  that changes with no event (a forge's merge status settling) would otherwise
  sit forever. Each lane rings once per park; it re-arms when the lane works
  again. Unknown ages never ring;
* ``slots``: worker slots have been free beside ``queued`` plan rows for N
  minutes (the plan has work and the chief is not starting it). A cap of 0
  never has a free slot, so it never rings for this. When this alone would
  ring, :meth:`FallbackWake.decide` first asks whether any queued row can
  start (``check_rows``; :mod:`src.chief.lanes.startable` answers it with the chief's
  drain rule). None can, or an open ``slots-idle`` question covers the slot:
  no ring, and the next look waits N minutes. An answer that could not be
  evaluated rings, since unknown is not "nothing to do". With Autopilot on,
  free slots wait for its pass to drain them first (``slots_held``).

The doorbell's safety holds: never while the chief is not idle, never while
its composer is dirty. A composer that reads unknown holds the ring until it
has read unknown for N minutes, then the ring goes through once, because an
unknown composer would otherwise hold it forever. At most one ring per N
minutes.

Pure: time and every fact come in as arguments, so tests drive it with a fake
clock. The launcher glue (observation, the ring, the log) is in
:mod:`app.webapp.chief_doorbell`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Collection, Dict, List, Mapping, Optional, Set, Tuple

from src.chief.identity import CHIEF_LABEL
from src.chief.planning.queue_status import QueueStatus, queue_status

#: How often the launcher evaluates the fallback. A minute is far below any
#: sensible N and keeps the session-host read off the doorbell's 3 s tick.
CHECK_SECONDS = 60.0

#: The cap scope that counts only sessions the chief dispatched.
_SCOPE_CHIEF = "chief"

#: Standing Telegram channel sessions carry this label prefix and are never
#: workers (the same rule as the chief's own worker count).
_CHANNEL_LABEL_PREFIX = "telegram:"

REASON_MAILBOX = "mailbox"
REASON_SLOTS = "slots"
REASON_LANE_IDLE = "lane-idle"


def queued_rows(plan_index: Mapping[str, Any]) -> Optional[int]:
    """How many plan queue rows wait as ``queued``; ``None`` for an unreadable
    plan (:func:`src.chief.planning.plan.read_plan_index`'s ``state``)."""
    if plan_index.get("state") != "ok":
        return None
    return sum(
        1 for row in plan_index.get("queue") or [] if queue_status(row) == QueueStatus.QUEUED
    )


def free_slots(
    live: List[Dict[str, Any]],
    chief_sid: str,
    cap: int,
    scope: str,
    managed: Optional[Collection[str]],
) -> Optional[int]:
    """Worker slots the chief could still fill.

    Counts alive sessions other than the chief and Telegram channel sessions;
    under the ``chief`` scope only those in the chief-managed registry. A
    ``chief`` scope whose registry could not be read (``managed`` ``None``)
    is unknown, never a guess.
    """
    if scope == _SCOPE_CHIEF and managed is None:
        return None
    alive = 0
    for sess in live:
        sid = str(sess.get("session_id") or "")
        label = str(sess.get("label") or "")
        if not sess.get("alive") or sid == chief_sid or label == CHIEF_LABEL:
            continue
        if label.startswith(_CHANNEL_LABEL_PREFIX):
            continue
        if scope == _SCOPE_CHIEF and sid not in (managed or ()):
            continue
        alive += 1
    return max(cap - alive, 0)


@dataclass(frozen=True)
class IdleLane:
    """A chief-managed lane idle at a turn end, and for how many seconds."""

    sid: str
    age: float


@dataclass(frozen=True)
class Facts:
    """One check's facts. ``None`` means the fact could not be read."""

    #: Seconds the oldest pending mailbox event has waited.
    oldest_age: Optional[float]
    free_slots: Optional[int]
    queued: Optional[int]
    #: The chief is at its prompt (the doorbell's own idle test).
    idle: Optional[bool]
    #: The session-host's ``composer_dirty``.
    dirty: Optional[bool]
    #: Set when the chief cannot be rung at all (no live chief, host down).
    blocked: Optional[str] = None
    #: The free slots wait for an autopilot pass to drain them before they ring.
    slots_held: bool = False
    #: Chief-managed lanes idle at a turn end; ``None`` when they could not be read.
    idle_lanes: Optional[Tuple[IdleLane, ...]] = ()

    @property
    def slots_idle(self) -> bool:
        return bool(self.free_slots and self.queued)


@dataclass(frozen=True)
class RowCheck:
    """Whether a queued row could start; ``startable`` ``None`` means the rule
    could not be evaluated."""

    startable: Optional[bool]
    detail: str = ""


@dataclass(frozen=True)
class Decision:
    ring: bool
    #: Why it rings (``mailbox``, ``slots`` or both, plus the detail), or why not.
    reason: str
    #: The slots trigger alone would ring: ask whether a row can start, then
    #: decide again with the answer.
    check_rows: bool = False


class FallbackWake:
    """The fallback's state: when it last rang, since when slots have sat
    idle, when no row was found startable and since when the composer has read
    unknown."""

    def __init__(self) -> None:
        self._last_check: Optional[float] = None
        self._last_ring: Optional[float] = None
        self._slots_since: Optional[float] = None
        self._unknown_since: Optional[float] = None
        #: ``(when, skip reason)`` of the last "no startable row" answer.
        self._held: Optional[Tuple[float, str]] = None
        #: Lanes already rung for in their current park.
        self._lanes_rung: Set[str] = set()

    def due(self, now: float) -> bool:
        """``True`` once per :data:`CHECK_SECONDS`; marks the check taken."""
        if self._last_check is not None and now - self._last_check < CHECK_SECONDS:
            return False
        self._last_check = now
        return True

    def reset(self) -> None:
        self._last_ring = self._slots_since = self._unknown_since = None
        self._held = None
        self._lanes_rung = set()

    def _parked(self, facts: Facts, window: float) -> List[IdleLane]:
        """Lanes idle for the window not yet rung for; a lane that left the idle
        list re-arms (an unreadable list changes nothing)."""
        if facts.idle_lanes is None:
            return []
        self._lanes_rung &= {lane.sid for lane in facts.idle_lanes}
        return [
            lane for lane in facts.idle_lanes
            if lane.age >= window and lane.sid not in self._lanes_rung
        ]

    def _reasons(self, facts: Facts, window: float, now: float) -> List[str]:
        reasons = []
        if facts.oldest_age is not None and facts.oldest_age >= window:
            reasons.append(f"{REASON_MAILBOX} (oldest event waited {int(facts.oldest_age // 60)} min)")
        parked = self._parked(facts, window)
        if parked:
            reasons.append(
                f"{REASON_LANE_IDLE} ({len(parked)} lane(s) idle at a turn end, "
                f"longest {int(max(lane.age for lane in parked) // 60)} min)"
            )
        if facts.slots_idle:
            if self._slots_since is None:
                self._slots_since = now
            held = self._held is not None and now - self._held[0] < window
            if now - self._slots_since >= window and not held and not facts.slots_held:
                reasons.append(
                    f"{REASON_SLOTS} ({facts.free_slots} free, {facts.queued} queued "
                    f"for {int((now - self._slots_since) // 60)} min)"
                )
        else:
            self._slots_since = self._held = None
        return reasons

    def _track_composer(self, facts: Facts, now: float) -> None:
        if facts.dirty is None and facts.blocked is None:
            if self._unknown_since is None:
                self._unknown_since = now
        else:
            self._unknown_since = None

    def decide(
        self, minutes: int, facts: Facts, now: float, rows: Optional[RowCheck] = None
    ) -> Decision:
        """Whether to ring now, and why (or why not). ``rows`` answers a
        previous decision's ``check_rows``."""
        if minutes <= 0:
            self.reset()
            return Decision(False, "off")
        window = minutes * 60.0
        self._track_composer(facts, now)
        if facts.blocked:
            return Decision(False, facts.blocked)
        reasons = self._reasons(facts, window, now)
        if not reasons:
            return Decision(False, self._held[1] if self._held else "nothing waiting")
        if self._last_ring is not None and now - self._last_ring < window:
            return Decision(False, "rang within the last window")
        if facts.idle is not True:
            return Decision(False, "chief not idle" if facts.idle is False else "chief status unknown")
        if facts.dirty is True:
            return Decision(False, "composer dirty")
        forced = ""
        if facts.dirty is None:
            since = now if self._unknown_since is None else self._unknown_since
            if now - since < window:
                return Decision(False, "composer unknown")
            forced = "; composer unknown past the window, ringing once anyway"
        if all(reason.startswith(REASON_SLOTS) for reason in reasons):
            if rows is None:
                return Decision(False, "queued rows not checked", check_rows=True)
            if rows.startable is False:
                self._held = (now, f"no startable row ({rows.detail})")
                return Decision(False, self._held[1])
            if rows.startable is None:
                forced += f"; startable rows unknown ({rows.detail}), ringing anyway"
        self._last_ring = now
        self._lanes_rung |= {lane.sid for lane in self._parked(facts, window)}
        self._unknown_since = None
        self._slots_since = self._held = None
        return Decision(True, "; ".join(reasons) + forced)
