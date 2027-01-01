"""The chief doorbell.

Every :data:`TICK_SECONDS` the canonical webapp checks three facts about the
standing fleet chief and, when all hold, types one fixed, data-free line into
its terminal (:data:`DOORBELL_LINE`):

* the chief is **idle at its prompt**: its Board status, computed through the
  same overlay ``GET /api/board`` uses (:func:`src.board.merge_sessions`), is
  ``idle-finished``, ``awaiting-input`` or ``waiting-on-task``. The last is
  the chief's normal state while lanes run (it ends every turn with a
  background waiter armed): its turn is over and its composer is free, so a
  typed line starts a new turn. ``tool-pending`` (a permission prompt) and
  ``awaiting-decision`` (a picker) are not idle: a typed line would land in
  the dialog, not the composer. A ``working`` label whose terminal has been
  silent for :data:`STALE_WORKING_SECONDS` is also idle: the label is known to
  stick, and the measured output age is the evidence, never
  the label alone. An ``unknown`` status is no evidence either way, so it rings only
  on a second witness: the chief's own screen shows an empty prompt and has been
  quiet for :data:`UNKNOWN_QUIET_SECONDS`;
* its composer is **clean**: the session-host's ``composer_dirty`` is
  ``False``. ``None`` (unknown, or a session-host too old to send it) never
  rings;
* its mailbox holds **pending** events, counted by file name alone per
  fleet-config ``docs/chief-mailbox.md``: root ``*.json`` plus stale claims.
  With Settings > Chief > Autopilot ``on``, a worker event no close-out pass has
  seen yet is not counted (:mod:`src.chief.autopilot`, run from this loop).

The ring is level-triggered. The condition must hold for :data:`DEBOUNCE_SECONDS`
first, so lanes that finish together become one ring. After a ring the bell
waits ``chief_rering_seconds`` (default :data:`BACKOFF_SECONDS`); a chief still idle with pending events after
that never got the ring, so it rings again. Seeing the chief busy, or the
mailbox empty, means the ring landed, and the back-off ends early.

Off unless ``WebappConfig.chief_doorbell`` is on (default off; the owner turns
it on from Settings > Chief > Doorbell). The config is re-read every
tick, so a Settings save takes effect without a restart. Canonical instance
only, like the coverage tick: a disposable gate webapp must never type into a
real session.

The line carries no count, issue number or worker text. Everything the chief
acts on comes from ``chief_ops.py inbox``.

A ring counts when the session-host confirms its submit (``submit_state``
``confirmed``), or when the chief then starts a turn. The host never confirms a
line as short as this one: it answers ``unconfirmed`` / ``unverified`` whether or
not the line landed, so the ring watches the chief for up to
:data:`LANDING_SECONDS` (:func:`_await_turn`). Anything else, no turn, a deferred
submit or Copilot leaving the line on its input, is logged as not delivered with
a plain reason (:mod:`src.chief.lanes.ring_log`), never as rung, and the back-off
re-ring covers it.

A missed wake must surface on its own. When the oldest pending event has
waited ``chief_unread_alert_minutes`` (default :data:`UNREAD_ALERT_SECONDS`), the tick logs one warning per backlog
with its current skip reason, and :func:`unread_mailbox_age` lets
``GET /api/board`` move the chief's card to Your turn with the wait shown.

A launcher-side fallback (:mod:`src.chief.lanes.fallback_wake`) runs on the same
loop, checked every minute under its own setting (``chief_fallback_minutes``,
0 = off) whatever the doorbell switch says: it rings the same line through
the same ring path when a mailbox event, a chief-managed lane idle at a turn end
or idle worker slots have waited N minutes, with the same idle and composer safety. Free slots ring only when a
queued row can start (:mod:`src.chief.lanes.startable`).

Breadcrumbs go to ``webapp/chief-doorbell.log``: every ring and its delivery
verdict, and every skip reason when it changes, repeated every
:data:`SKIP_REPEAT_SECONDS` while it holds (a 3 s tick logging each skip would
be ~29k lines a day). The last decision is also kept in memory
(:func:`last_decision`), for the chief's row and ``chief_ops.py doctor``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Optional, Set, Tuple

from app.webapp.route_pools import (
    BOARD_FILES,
    OUTBOUND,
    SESSION_FILES,
    SESSION_HOST,
    run_on,
)
from app.webapp.routers import misc
from app.webapp.routers.board import board_chief
from app.webapp.routers.board.board_spawn import read_live_sessions
from src import audit, board
from src.board.cards import card_status
from src.chief.autopilot import AutopilotCheck, autopilot_mode
from src.chief.lanes import fallback_wake, ring_log, startable
from src.chief.lanes import timings as chief_timings
from src.chief.planning import plan as chief_plan
from src.chief_session_end import read_registry
from src.clients import session as session_client
from src.session_view.conversation import copilot_session
from src.session_view.reading.automatic_turns import (
    DOORBELL_LINE,
    ORIGIN_DOORBELL,
    record_injected,
)
from src.session_view.screen import capture_screen

logger = logging.getLogger(__name__)

TICK_SECONDS = 3.0
DEBOUNCE_SECONDS = 3.0
#: The re-ring back-off when the config has no usable ``chief_rering_seconds``.
BACKOFF_SECONDS = float(chief_timings.default("chief_rering_seconds"))

#: A ``working`` chief whose terminal has been silent this long is a stuck
#: label, not a busy chief: a real turn repaints its spinner many times a
#: second, so ten quiet minutes is two orders past any honest pause.
STALE_WORKING_SECONDS = 600.0

#: How long an ``unknown`` chief's terminal must be quiet before its screen is believed:
#: a running turn repaints many times a second.
UNKNOWN_QUIET_SECONDS = 5.0

#: How long a typed line has to start the chief's turn, and how often to look.
#: Copilot's own prompt hook moves the status 3 to 7 s after the Enter.
LANDING_SECONDS = 20.0
LANDING_POLL_SECONDS = 1.0

#: Statuses an idle chief reaches only by starting a turn. ``unknown`` is not one.
TURN_STATUSES = frozenset(
    {card_status.WORKING, card_status.TOOL_PENDING, card_status.AWAITING_DECISION}
)

#: For a chief already labelled ``working`` (a stuck label), output this long after
#: the send is its turn running: the typed line's own echo is over within a second.
TURN_OUTPUT_SECONDS = 5.0

#: An unchanged skip reason is logged again this often, so a long hold shows
#: in ``chief-doorbell.log`` instead of vanishing after its first line.
SKIP_REPEAT_SECONDS = 600.0

#: A ``.claimed/`` claim older than this counts as pending again; the config's
#: ``chief_reoffer_minutes`` wins, the same value ``chief_ops.py inbox`` reads.
CLAIM_STALE_MS = chief_timings.default("chief_reoffer_minutes") * 60_000

#: A pending event this old means the chief missed its wake: the back-off
#: re-rings every minute, so fifteen minutes is many rings that did not land.
#: The config's ``chief_unread_alert_minutes`` wins.
UNREAD_ALERT_SECONDS = chief_timings.default("chief_unread_alert_minutes") * 60.0

#: Root events and claims alike are ``<epoch-ms>-<id>.json``.
_STAMPED_NAME = re.compile(r"^(\d+)-(.+)\.json$")

#: Board statuses that mean "at its prompt, nothing pending on screen".
#: ``waiting-on-task`` is included because the chief ends every turn with a
#: background waiter armed: its turn is over and its composer is free, and a
#: typed line starts a new turn while the waiter keeps running.
IDLE_STATUSES = card_status.DOORBELL_IDLE


def _timing(cfg: object, key: str) -> int:
    """A tunable timing from the config, or its default when absent or not a
    positive whole number (a stub config, or a hand edit gone wrong)."""
    value = getattr(cfg, key, None)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return chief_timings.default(key)
    return value


def rering_seconds(cfg: object) -> float:
    return float(_timing(cfg, "chief_rering_seconds"))


def unread_alert_seconds(cfg: object) -> float:
    return _timing(cfg, "chief_unread_alert_minutes") * 60.0


def claim_stale_ms(cfg: object) -> int:
    return _timing(cfg, "chief_reoffer_minutes") * 60_000


def doorbell_on(cfg: object) -> bool:
    """Only a real ``True`` arms it: it types into a live session, so a
    config without the key (a stub) or a non-boolean reads as off."""
    return getattr(cfg, "chief_doorbell", False) is True


def _is_counted_name(entry: Any) -> bool:
    return (
        entry.name.endswith(".json")
        and not entry.name.startswith(".")
        and entry.is_file()
    )


@dataclass(frozen=True)
class PendingScan:
    """The pending count, and the oldest stamp among the pending names
    (``None`` when none carries one)."""

    count: int
    oldest_ms: Optional[int] = None

    def oldest_age(self, now_ms: int) -> Optional[float]:
        if self.oldest_ms is None or self.count <= 0:
            return None
        return max(0.0, (now_ms - self.oldest_ms) / 1000.0)


def _stamp(name: str) -> Optional[int]:
    match = _STAMPED_NAME.match(name)
    return int(match.group(1)) if match else None


def _oldest(stamps: List[Optional[int]]) -> Optional[int]:
    known = [s for s in stamps if s is not None]
    return min(known) if known else None


#: Given the root's event names, those the bells leave to the autopilot pass for
#: now (:meth:`src.chief.autopilot.AutopilotCheck.held_events`).
Hold = Callable[[List[str]], FrozenSet[str]]


def scan_pending(
    inbox_dir: Path, now_ms: int, stale_ms: int = CLAIM_STALE_MS, hold: Optional[Hold] = None
) -> Optional[PendingScan]:
    """Pending events in ``inbox_dir`` by the mailbox contract's counting rule.

    ``R + S``: regular, non-dot ``*.json`` files in the root, plus those in
    ``.claimed/`` whose claim is stale (or carries no readable time). Opens no
    file unless ``hold`` (the autopilot, when on) reads a root event's kind;
    the root events it holds are not counted. A missing directory is ``0``; one
    present but not listable is ``None`` (unknown), never ``0``. A stale claim's stamp is its claim
    time, so the oldest age it gives is a lower bound.
    """
    try:
        with os.scandir(inbox_dir) as entries:
            names = [e.name for e in entries if _is_counted_name(e)]
        held = hold(names) if hold is not None and names else frozenset()
        root = [_stamp(name) for name in names if name not in held]
    except FileNotFoundError:
        return PendingScan(0)
    except OSError:
        return None
    claimed_dir = inbox_dir / ".claimed"
    try:
        with os.scandir(claimed_dir) as entries:
            names = [e.name for e in entries if _is_counted_name(e)]
    except FileNotFoundError:
        return PendingScan(len(root), _oldest(root))
    except OSError:
        return None
    stale = []
    for name in names:
        stamp = _stamp(name)
        if stamp is None or now_ms - stamp >= stale_ms:
            stale.append(stamp)
    return PendingScan(len(root) + len(stale), _oldest(root + stale))


def count_pending(inbox_dir: Path, now_ms: int) -> Optional[int]:
    """:func:`scan_pending`'s count alone."""
    scan = scan_pending(inbox_dir, now_ms)
    return None if scan is None else scan.count


def unread_mailbox_age(cfg: Any) -> Optional[float]:
    """Seconds the oldest pending event has waited, once that passes the
    configured unread alert with the doorbell on; else ``None``.

    Read from the inbox alone, independent of the doorbell's tick, so the
    Board shows a missed wake whatever the bell decided."""
    if cfg is None or not doorbell_on(cfg):
        return None
    now_ms = int(time.time() * 1000)
    scan = scan_pending(Path(cfg.chief_inbox_dir), now_ms, claim_stale_ms(cfg))
    age = None if scan is None else scan.oldest_age(now_ms)
    if age is None or age < unread_alert_seconds(cfg):
        return None
    return age


@dataclass(frozen=True)
class Observation:
    """One tick's facts. ``None`` in a field means it could not be read."""

    pending: Optional[int]
    chief_sid: Optional[str] = None
    status: Optional[str] = None
    dirty: Optional[bool] = None
    #: Seconds since the chief's terminal last produced output; ``None`` when
    #: the session-host sent no usable stamp.
    output_age: Optional[float] = None
    #: Set when a fact could not be established (host unreadable, no chief).
    blocked: Optional[str] = None
    #: Seconds the oldest pending event has waited; ``None`` when unknown.
    oldest_age: Optional[float] = None
    #: For an ``unknown`` status only: whether the chief's screen shows an empty prompt.
    at_prompt: Optional[bool] = None

    @property
    def idle(self) -> Optional[bool]:
        if self.status is None:
            return None
        if self.status == card_status.UNKNOWN:
            quiet = self.output_age is not None and self.output_age >= UNKNOWN_QUIET_SECONDS
            return True if self.at_prompt and quiet else None
        if self.status == "working" and self.output_age is not None:
            return self.output_age >= STALE_WORKING_SECONDS
        return self.status in IDLE_STATUSES

    def summary(self) -> str:
        age = "-" if self.output_age is None else f"{self.output_age:.0f}s"
        oldest = "-" if self.oldest_age is None else f"{self.oldest_age:.0f}s"
        return (
            f"idle={self.idle} status={self.status} dirty={self.dirty} "
            f"output_age={age} at_prompt={self.at_prompt} pending={self.pending} oldest={oldest} "
            f"chief={(self.chief_sid or '-')[:8]}"
        )


def _output_age(stamp: Any, now_epoch: float) -> Optional[float]:
    """Seconds since the host's ``last_output_at`` epoch stamp, or ``None``
    when it is absent or not a positive number (an older host, ``0`` for
    "never recorded"). A stamp ahead of the clock reads as age ``0``."""
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or stamp <= 0:
        return None
    return max(0.0, now_epoch - float(stamp))


def _at_empty_prompt(chief: Dict[str, Any]) -> Optional[bool]:
    """Whether the chief's screen shows Copilot's empty prompt, with no dialog, menu, typed
    text or running turn; ``None`` when the screen cannot be read."""
    lines = capture_screen.read_screen(
        audit.transcript_path(str(chief.get("session_id") or "")),
        int(chief.get("rows") or 40), int(chief.get("cols") or 120),
    )
    return None if not lines else copilot_session.switch_refusal(lines) is None


def autopilot_hold(cfg: Any, autopilot: Optional[AutopilotCheck], now_ms: int) -> Optional[Hold]:
    """The root events ``autopilot`` keeps from the bells this tick, as a :data:`Hold`."""
    if autopilot is None:
        return None
    return lambda names: autopilot.held_events(cfg, names, now_ms)


async def observe(cfg: Any, autopilot: Optional[AutopilotCheck] = None) -> Observation:
    """Read the chief's facts, the file and session reads off the loop.

    The pending count runs first and an empty mailbox stops there, so the
    steady state costs two directory listings and no session reads. The label
    reconcile stays on the loop, as in ``GET /api/board``: it schedules the
    chief-pointer write with ``create_task``.
    """
    now_ms = int(time.time() * 1000)
    scan = await run_on(
        BOARD_FILES, scan_pending, Path(cfg.chief_inbox_dir), now_ms, claim_stale_ms(cfg),
        autopilot_hold(cfg, autopilot, now_ms),
    )
    pending = None if scan is None else scan.count
    oldest_age = None if scan is None else scan.oldest_age(now_ms)
    if not pending:
        return Observation(pending=pending)
    obs, _live = await observe_chief(cfg, pending, oldest_age)
    return obs


async def observe_chief(
    cfg: Any, pending: Optional[int], oldest_age: Optional[float]
) -> Tuple[Observation, List[Dict[str, Any]]]:
    """The chief's facts beside a mailbox reading already taken, plus the
    live session list they came from (empty when it could not be read)."""
    (live, host_error), state = await asyncio.gather(
        run_on(SESSION_HOST, read_live_sessions, cfg.session_host_port),
        run_on(BOARD_FILES, board.read_sessions_state, Path(cfg.sessions_state_file)),
    )
    if host_error is not None:
        return Observation(
            pending=pending,
            oldest_age=oldest_age,
            blocked=f"session-host unreadable: {host_error}",
        ), []
    live = board_chief._reconcile_chief_labels(
        live, state["rows"], cfg.fleet_config_dir
    )
    chief = board_chief._find_chief(live)
    if not chief:
        return Observation(pending=pending, oldest_age=oldest_age, blocked="no live chief"), live
    sid = str(chief.get("session_id") or "")
    # A session-host that predates the composer field sends none: unknown.
    dirty = chief.get("composer_dirty")
    if not isinstance(dirty, bool):
        dirty = None
    status = None
    cards = await run_on(BOARD_FILES, board.merge_sessions, live, state["rows"])
    for card in cards:
        if str(card.get("session_id") or "") == sid:
            status = str(card.get("status") or "") or None
            break
    at_prompt = None
    if status == card_status.UNKNOWN:
        at_prompt = await run_on(SESSION_FILES, _at_empty_prompt, chief)
    return Observation(
        pending=pending,
        chief_sid=sid,
        at_prompt=at_prompt,
        status=status,
        dirty=dirty,
        output_age=_output_age(chief.get("last_output_at"), time.time()),
        oldest_age=oldest_age,
    ), live


class Doorbell:
    """The debounce + back-off state machine. Pure: time comes in as an
    argument, so tests drive it without sleeping."""

    def __init__(self) -> None:
        self._eligible_since: Optional[float] = None
        self._last_ring: Optional[float] = None
        self._alarmed = False

    def unread_alarm(self, obs: Observation, after: float = UNREAD_ALERT_SECONDS) -> bool:
        """``True`` once per backlog, on the first tick its oldest event has
        waited ``after`` seconds; an emptied mailbox re-arms it."""
        if obs.pending is not None and obs.pending <= 0:
            self._alarmed = False
            return False
        if obs.oldest_age is None or obs.oldest_age < after:
            return False
        if self._alarmed:
            return False
        self._alarmed = True
        return True

    def decide(self, obs: Observation, now: float, backoff: float = BACKOFF_SECONDS) -> str:
        """``"ring"``, or the reason not to; ``backoff`` is the re-ring wait."""
        if obs.blocked:
            self._eligible_since = None
            return obs.blocked
        if obs.pending is None:
            self._eligible_since = None
            return "pending unknown"
        if obs.pending <= 0:
            # The chief drained its mailbox: the last ring (if any) landed.
            self._eligible_since = None
            self._last_ring = None
            return "mailbox empty"
        if obs.idle is not True:
            self._eligible_since = None
            if obs.idle is False:
                # Busy: the chief took the ring, or is working anyway. A
                # later idle with pending events is a new condition.
                self._last_ring = None
                return f"chief not idle ({obs.status})"
            if obs.status is None or obs.at_prompt:
                return "chief status unknown"
            screen = "its screen unreadable" if obs.at_prompt is None else "its screen not at an empty prompt"
            return f"chief status unknown, {screen}"
        if obs.dirty is not False:
            self._eligible_since = None
            return "composer dirty" if obs.dirty else "composer unknown"
        if self._last_ring is not None and now - self._last_ring < backoff:
            return "backing off after ring"
        if self._eligible_since is None:
            self._eligible_since = now
        if now - self._eligible_since < DEBOUNCE_SECONDS:
            return "debouncing"
        self._eligible_since = None
        self._last_ring = now
        return "ring"


class _SkipLog:
    """Log a skip reason when it changes, and again every
    :data:`SKIP_REPEAT_SECONDS` while it holds."""

    def __init__(self) -> None:
        self._last: Optional[str] = None
        self._logged_at: float = 0.0

    def note(self, reason: str, obs: Optional[Observation], now: float) -> None:
        if reason == self._last and now - self._logged_at < SKIP_REPEAT_SECONDS:
            return
        self._last = reason
        self._logged_at = now
        detail = f" ({obs.summary()})" if obs is not None else ""
        logger.info("🔕 chief doorbell skip: %s%s", reason, detail)

    def reset(self) -> None:
        self._last = None


@dataclass
class _LastDecision:
    """The doorbell's newest decision that says something about waiting mail."""

    decision: str
    why: Optional[str]
    since: float
    waiting: bool


_last: Optional[_LastDecision] = None


def _remember(decision: str, why: Optional[str] = None) -> None:
    """Keep ``decision`` (``rang``, ``failed`` or ``skipped``), dated from when it began."""
    global _last
    if _last is not None and _last.waiting and (_last.decision, _last.why) == (decision, why):
        return
    _last = _LastDecision(decision, why, time.time(), waiting=True)


def _remember_skip(reason: str, obs: Optional[Observation]) -> None:
    if obs is not None and obs.pending == 0 and _last is not None:
        _last.waiting = False
    if reason not in ring_log.PASSING_SKIPS:
        _remember("skipped", ring_log.plain_skip(reason))


def last_decision() -> Optional[Dict[str, Any]]:
    """The newest decision with its age, or ``None`` when none was taken since the webapp
    started. ``waiting`` is whether mail still waits behind it."""
    if _last is None:
        return None
    return {
        "decision": _last.decision, "why": _last.why,
        "age_seconds": int(max(0.0, time.time() - _last.since)), "waiting": _last.waiting,
    }


def held_ring(cfg: Any) -> Optional[Dict[str, Any]]:
    """:func:`last_decision` while the doorbell is on and holds back a ring for waiting mail,
    else ``None``: what the chief's row shows."""
    last = last_decision()
    if last is None or not last["waiting"] or last["decision"] == "rang" or not doorbell_on(cfg):
        return None
    return last


async def tick_once(
    cfg: Any,
    bell: Doorbell,
    skips: _SkipLog,
    *,
    now: Callable[[], float] = time.monotonic,
    observe_fn: Callable[[Any], Awaitable[Observation]] = observe,
    send_fn: Callable[..., Dict[str, Any]] = session_client.send_input,
    record_fn: Callable[..., bool] = record_injected,
) -> str:
    """One tick. Returns the decision (``"ring"``, a skip reason, or ``"off"``)."""
    tick_now = now()
    if cfg is None or not doorbell_on(cfg):
        skips.note("off", None, tick_now)
        _remember_skip("off", None)
        return "off"
    try:
        obs = await observe_fn(cfg)
    except Exception as exc:  # noqa: BLE001 — a failed read is a skip, never a crash
        reason = f"observe failed: {exc}"
        skips.note(reason, None, tick_now)
        _remember_skip(reason, None)
        return reason
    decision = bell.decide(obs, tick_now, rering_seconds(cfg))
    if bell.unread_alarm(obs, unread_alert_seconds(cfg)):
        logger.warning(
            "⚠️ chief has not read its mailbox for %d min, doorbell decision: %s (%s)",
            int((obs.oldest_age or 0) // 60), decision, obs.summary(),
        )
    if decision != "ring":
        skips.note(decision, obs, tick_now)
        _remember_skip(decision, obs)
        return decision
    skips.reset()
    verdict = await _ring(cfg, obs, send_fn, record_fn, "chief doorbell", "")
    _remember("rang" if verdict == "ring" else "failed", None if verdict == "ring" else verdict)
    return verdict


def _turn_started(before: Observation, after: Observation, elapsed: float) -> bool:
    """Whether ``after``, read ``elapsed`` seconds past the send, shows the chief took the line."""
    if after.chief_sid != before.chief_sid:
        return False
    if before.status == after.status == card_status.UNKNOWN:
        # No status either side: the screen left its prompt and output ran past the line's echo.
        ran = after.output_age is not None and elapsed - after.output_age >= TURN_OUTPUT_SECONDS
        return after.at_prompt is False and ran
    if after.status not in TURN_STATUSES:
        return False
    if before.status not in TURN_STATUSES:
        return True
    return after.output_age is not None and elapsed - after.output_age >= TURN_OUTPUT_SECONDS


async def _await_turn(cfg: Any, before: Observation) -> Optional[str]:
    """``None`` once the chief started a turn after a typed line, else why that was not seen."""
    sent = time.monotonic()
    seen = False
    # request-budget-exempt: a one-shot wait inside one ring, capped by LANDING_SECONDS
    while time.monotonic() - sent < LANDING_SECONDS:
        await asyncio.sleep(LANDING_POLL_SECONDS)
        try:
            after, _live = await observe_chief(cfg, before.pending, before.oldest_age)
        except Exception as exc:  # noqa: BLE001 — an unread chief is not a verdict
            logger.debug("chief ring: chief unreadable after the send (%r)", exc)
            continue
        seen = seen or after.status is not None
        if _turn_started(before, after, time.monotonic() - sent):
            return None
    return ring_log.NO_TURN if seen else ring_log.UNREADABLE


async def _host_build(cfg: Any) -> Tuple[str, str]:
    """The session host's ``(sha, freshness against this webapp)`` for a failed ring's line."""
    try:
        facts = await run_on(OUTBOUND, misc.session_host_against_webapp, cfg.session_host_port)
    except Exception as exc:  # noqa: BLE001 — the failed ring is still logged
        logger.debug("chief ring: session host build unreadable (%r)", exc)
        return "unknown", "unknown"
    return facts["git_sha"] or "unknown", facts["freshness"]


async def _ring(
    cfg: Any,
    obs: Observation,
    send_fn: Callable[..., Dict[str, Any]],
    record_fn: Callable[..., bool],
    who: str,
    why: str,
) -> str:
    """Type the doorbell line into the chief. ``who`` names the caller in the
    log and ``why`` is appended to its lines (the fallback's reason)."""
    # Taken before the send: the transcript line can land before send_input
    # returns, and the ledger row must not be later than the line it matches.
    sent_at = time.time()
    try:
        result = await run_on(
            SESSION_HOST, send_fn, cfg.session_host_port, obs.chief_sid, DOORBELL_LINE, True
        )
    except session_client.SessionHostError as exc:
        # The back-off already started: a host that refuses the write is
        # retried later, not hammered every tick.
        sha, freshness = await _host_build(cfg)
        logger.warning(
            "⚠️ %s ring failed: %s status=%s %s (%s)%s host=%s/%s why=[%s]",
            who, type(exc).__name__, exc.status, exc, obs.summary(), why,
            sha, freshness, ring_log.refused_why(exc, freshness),
        )
        return "ring failed"
    # The Chat pane folds this turn from the row; a failed write is logged by
    # the ledger and only leaves the turn to the fixed-line match.
    await run_on(
        SESSION_FILES, record_fn, obs.chief_sid, DOORBELL_LINE, ORIGIN_DOORBELL, now=sent_at
    )
    body = result if isinstance(result, dict) else {}
    verdict, proof, lost = ring_verdict(body), "submit confirmed", None
    if verdict != "ring" and body.get("delivered") is True and body.get("submit_state") == "unconfirmed":
        lost = await _await_turn(cfg, obs)
        if lost is None:
            verdict, proof = "ring", "chief started a turn"
    after = int(time.time() - sent_at)
    if verdict == "ring":
        logger.info(
            "🔔 %s rang, %s after=%ds (%s) reason=%s%s",
            who, proof, after, obs.summary(), body.get("reason"), why,
        )
        return verdict
    sha, freshness = await _host_build(cfg)
    logger.warning(
        "⚠️ %s ring not delivered: submit_state=%s delivered=%s "
        "reason=%s after=%ds (%s)%s host=%s/%s why=[%s]",
        who, body.get("submit_state"), body.get("delivered"), body.get("reason"), after,
        obs.summary(), why, sha, freshness, lost or ring_log.undelivered_why(body, freshness),
    )
    return verdict


def ring_verdict(body: Dict[str, Any]) -> str:
    """The host's own word: ``"ring"`` only for a delivered, confirmed submit; anything
    it did not confirm (deferred, unconfirmed, untaken, a field missing) is
    ``"ring not delivered"``."""
    if body.get("delivered") is True and body.get("submit_state") == "confirmed":
        return "ring"
    return "ring not delivered"


async def tick_forever(app: Any) -> None:
    """The lifespan loop. Reads ``app.state.webapp_config`` every tick."""
    bell = Doorbell()
    skips = _SkipLog()
    fallback = fallback_wake.FallbackWake()
    fallback_skips = _SkipLog()
    autopilot = AutopilotCheck()
    observe_bell = functools.partial(observe, autopilot=autopilot)
    observe_back = functools.partial(observe_fallback, autopilot=autopilot)
    passing: Optional[asyncio.Task[None]] = None
    while True:
        cfg = getattr(app.state, "webapp_config", None)
        try:
            await tick_once(cfg, bell, skips, observe_fn=observe_bell)
        except Exception:  # noqa: BLE001 — never take the lifespan down
            logger.exception("❌ chief doorbell tick failed")
        try:
            await fallback_tick_once(cfg, fallback, fallback_skips, observe_fn=observe_back)
        except Exception:  # noqa: BLE001 — never take the lifespan down
            logger.exception("❌ chief fallback tick failed")
        # Its own task: a pass can run for minutes and must not hold the bells back.
        if autopilot_mode(cfg) != "off" and (passing is None or passing.done()):
            passing = asyncio.create_task(autopilot_pass(cfg, autopilot))
        await asyncio.sleep(TICK_SECONDS)


async def autopilot_pass(cfg: Any, autopilot: AutopilotCheck) -> None:
    """One autopilot check off the loop; a failure is logged and never takes the lifespan down."""
    try:
        await run_on(OUTBOUND, autopilot.step, cfg, logger)
    except Exception:  # noqa: BLE001 — never take the lifespan down
        logger.exception("❌ chief autopilot step failed")


def fallback_minutes(cfg: object) -> int:
    """The fallback window in minutes; anything but a real positive int is off."""
    value = getattr(cfg, "chief_fallback_minutes", 0)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(value, 0)


def _slot_inputs(cfg: Any) -> Tuple[Optional[int], Optional[Set[str]]]:
    """``(queued plan rows, chief-managed sids)``, each ``None`` when unreadable."""
    queued = fallback_wake.queued_rows(chief_plan.read_plan_index(Path(cfg.chief_plan_file)))
    registry = read_registry(Path(cfg.chief_managed_file))
    return queued, (None if registry is None else set(registry))


def idle_lanes(
    cfg: Any, live: List[Dict[str, Any]], chief_sid: str, managed: Optional[Set[str]], now: float
) -> Optional[Tuple[fallback_wake.IdleLane, ...]]:
    """Chief-managed lanes idle at a turn end, each with how long.

    A lane's age is the shorter of its terminal's silence and the time since its
    last published turn end, so a lane the chief steered, or one that produced a
    newer event, is not counted as parked. A lane whose terminal silence is
    unknown is left out, never counted. ``None`` when the registry could not be read.
    """
    if managed is None:
        return None
    state = board.read_sessions_state(Path(cfg.sessions_state_file))
    by_sid = {str(sess.get("session_id") or ""): sess for sess in live}
    lanes = []
    for card in board.merge_sessions(live, state["rows"]):
        sid = str(card.get("session_id") or "")
        sess = by_sid.get(sid)
        if sid == chief_sid or sid not in managed or sess is None or not sess.get("alive"):
            continue
        if card.get("status") != card_status.IDLE_FINISHED:
            continue
        age = _output_age(sess.get("last_output_at"), now)
        if age is None:
            continue
        try:
            stamp = Path(cfg.chief_inbox_dir) / f".turn-end-{sid}.stamp"
            age = min(age, max(0.0, now - stamp.stat().st_mtime))
        except OSError:
            pass  # no stamp (the hook never published one): the terminal's silence stands
        lanes.append(fallback_wake.IdleLane(sid, age))
    return tuple(lanes)


async def observe_fallback(
    cfg: Any, autopilot: Optional[AutopilotCheck] = None
) -> Tuple[Observation, fallback_wake.Facts]:
    """The fallback's facts: the mailbox, the chief and the worker slots. ``autopilot``
    keeps back what its pass has yet to see, and takes this slot reading for the next one."""
    now_ms = int(time.time() * 1000)
    scan = await run_on(
        BOARD_FILES, scan_pending, Path(cfg.chief_inbox_dir), now_ms, claim_stale_ms(cfg),
        autopilot_hold(cfg, autopilot, now_ms),
    )
    pending = None if scan is None else scan.count
    oldest_age = None if scan is None else scan.oldest_age(now_ms)
    (obs, live), (queued, managed) = await asyncio.gather(
        observe_chief(cfg, pending, oldest_age),
        run_on(BOARD_FILES, _slot_inputs, cfg),
    )
    free = None
    lanes: Optional[Tuple[fallback_wake.IdleLane, ...]] = None
    if obs.chief_sid:
        free = fallback_wake.free_slots(
            live, obs.chief_sid, int(cfg.chief_worker_cap),
            str(cfg.chief_worker_cap_scope), managed,
        )
        lanes = await run_on(BOARD_FILES, idle_lanes, cfg, live, obs.chief_sid, managed, time.time())
    slots_held = False
    if autopilot is not None:
        reading = None if free is None or queued is None else (free, queued)
        autopilot.note_reading(reading, obs.chief_sid)
        slots_held = autopilot.holds_slot_ring(cfg, reading)
    facts = fallback_wake.Facts(
        oldest_age=oldest_age, free_slots=free, queued=queued,
        idle=obs.idle, dirty=obs.dirty, blocked=obs.blocked, slots_held=slots_held,
        idle_lanes=lanes,
    )
    return obs, facts


async def check_queued_rows(cfg: Any, chief_sid: str) -> fallback_wake.RowCheck:
    """Whether a queued row can start, by the chief's drain rule, off the loop."""
    return await run_on(
        OUTBOUND, startable.check_rows, cfg.fleet_config_dir, cfg.chief_plan_file, chief_sid
    )


async def fallback_tick_once(
    cfg: Any,
    fallback: fallback_wake.FallbackWake,
    skips: _SkipLog,
    *,
    now: Callable[[], float] = time.monotonic,
    observe_fn: Callable[[Any], Awaitable[Tuple[Observation, fallback_wake.Facts]]] = observe_fallback,
    rows_fn: Callable[[Any, str], Awaitable[fallback_wake.RowCheck]] = check_queued_rows,
    send_fn: Callable[..., Dict[str, Any]] = session_client.send_input,
    record_fn: Callable[..., bool] = record_injected,
) -> str:
    """One fallback check, at most every :data:`fallback_wake.CHECK_SECONDS`.

    Returns ``"ring"`` or ``"ring not delivered"`` after a ring, else a skip
    reason, ``"off"`` or ``"not due"``. Runs whatever the doorbell switch says:
    it is the backup for a doorbell that is off or missed.
    """
    tick_now = now()
    minutes = 0 if cfg is None else fallback_minutes(cfg)
    if minutes <= 0:
        fallback.reset()
        skips.note("fallback off", None, tick_now)
        return "off"
    if not fallback.due(tick_now):
        return "not due"
    try:
        obs, facts = await observe_fn(cfg)
        decision = fallback.decide(minutes, facts, tick_now)
        if decision.check_rows:
            rows = await rows_fn(cfg, str(obs.chief_sid or ""))
            # The check takes seconds: the safety holds read the chief again.
            obs, facts = await observe_fn(cfg)
            decision = fallback.decide(minutes, facts, tick_now, rows)
    except Exception as exc:  # noqa: BLE001 — a failed read is a skip, never a crash
        reason = f"fallback observe failed: {exc}"
        skips.note(reason, None, tick_now)
        return reason
    if not decision.ring:
        skips.note(f"fallback skip: {decision.reason}", obs, tick_now)
        return decision.reason
    skips.reset()
    return await _ring(
        cfg, obs, send_fn, record_fn, "chief fallback", f" fallback={decision.reason}"
    )
