"""Run ``chief_ops.py autopilot`` from the chief tick.

The verb closes out a finished chief lane (verify, stop, plan row merged,
sweep, ack) and then drains the plan into free slots, all without the chief
model; its rules and rails live in the Copilot folder
(``copilot/skills/_lib/chief/autopilot.py``). This module only decides when a
pass is worth a process, logs what it said, and says which mail and free slots
the bells leave to it meanwhile. It never reads or writes the plan, the mailbox
claims or the journal itself.

Settings > Chief > Autopilot (``chief_autopilot``) picks the mode: ``off``
spawns nothing, ``dry-run`` passes ``--dry-run`` (the verb journals what it
would do and changes nothing), ``on`` runs it for real. Any other stored value
reads as ``off``.

A pass is worth a process when a ``turn-end`` or ``session-end`` event sits in
the mailbox root that no pass has been run for, or when the fallback tick read
free worker slots beside a queued row (asked again at most every
:data:`RECHECK_SECONDS` while that reading stays the same). A pass that times
out, crashes, exits non-zero or prints no ``AUTOPILOT=`` line is ``unknown``:
it is logged with its reason, never read as done, and tried again after
:data:`RECHECK_SECONDS`. The launcher runs one pass at a time; a chief running
the verb by hand at the same moment loses or wins each event by the mailbox's
atomic claim.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

from src._fleet_contract import fleet_python
from src.board.owner import owner_checks
from src.clients import gitlab as forge
from src.subprocess_flags import NO_WINDOW
from src.webapp_settings.values import (
    DEFAULT_CHIEF_AUTOPILOT,
    VALID_CHIEF_AUTOPILOT_MODES,
)

logger = logging.getLogger(__name__)

MODES = VALID_CHIEF_AUTOPILOT_MODES
#: Event kinds the verb can close out; every other kind is the chief's.
WORKER_KINDS = frozenset({"turn-end", "session-end"})
#: One pass reads GitLab per event, verifies, stops, sweeps and drains, and may
#: poll the Board up to 60 s for an unconfirmed dispatch; room for a loaded PC.
CLI_TIMEOUT_SECONDS = 300.0
#: How soon an unchanged free-slot reading, or a pass that ended unknown, is asked again.
RECHECK_SECONDS = 300.0
#: The longest a worker event is kept from the bells: room for a pass already in
#: flight to time out and the next one to time out too.
HOLD_SECONDS = 2 * CLI_TIMEOUT_SECONDS + 60.0

#: The env var the helper reads to leave the chief's own card out of the busy repos.
_CALLER_SID_ENV = "APP_LAUNCHER_SESSION_ID"
_SUMMARY = "AUTOPILOT="
_EVENT_STAMP = re.compile(r"^(\d+)-.+\.json$")

#: ``(free slots, queued rows)`` as the fallback tick read them; ``None`` unread.
SlotReading = Optional[Tuple[int, int]]
#: ``(Copilot folder, verb arguments, chief sid)`` to ``(exit code, stdout, stderr)``.
Runner = Callable[[str, List[str], str], Tuple[int, str, str]]


def autopilot_mode(cfg: Any) -> str:
    """The ``chief_autopilot`` switch; anything but a known mode reads as off."""
    value = getattr(cfg, "chief_autopilot", DEFAULT_CHIEF_AUTOPILOT)
    return value if isinstance(value, str) and value in MODES else DEFAULT_CHIEF_AUTOPILOT


def checked_mode(raw: Any) -> str:
    """The value to store from a Settings save, or ``ValueError``."""
    if isinstance(raw, str) and raw.strip().lower() in MODES:
        return raw.strip().lower()
    raise ValueError(f"chief_autopilot must be one of {MODES}; got {raw!r}")


def cli_args(mode: str, plan_file: str, inbox_dir: str) -> List[str]:
    """The verb's arguments for ``mode`` (``dry-run`` or ``on``)."""
    args = ["autopilot", "--plan-file", plan_file, "--inbox", inbox_dir]
    return args + ["--dry-run"] if mode == "dry-run" else args


def _run_pass(fleet_config_dir: str, args: List[str], chief_sid: str) -> Tuple[int, str, str]:
    """One pass of the verb as a child process. Tests pass their own runner instead."""
    root = Path(str(fleet_config_dir or "").strip())
    script = root / "skills" / "_lib" / "chief_ops.py"
    if not str(fleet_config_dir or "").strip() or not script.is_file():
        raise FileNotFoundError("the Copilot folder has no chief_ops.py")
    env = owner_checks.cli_env()
    env.pop(_CALLER_SID_ENV, None)
    if chief_sid:
        env[_CALLER_SID_ENV] = chief_sid
    proc = subprocess.run(  # noqa: S603 -- fixed script under the configured Copilot folder
        [str(fleet_python(root)), str(script), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=CLI_TIMEOUT_SECONDS, creationflags=NO_WINDOW, env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


def outcome(code: int, out: str, err: str) -> Tuple[Optional[str], Optional[str]]:
    """``(summary line, why it is unknown)`` for one finished run.

    Done only on exit 0 with an ``AUTOPILOT=done|dry-run`` line; the verb exits
    1 when an event or its drain read as unknown."""
    summary = next((line for line in out.splitlines() if line.startswith(_SUMMARY)), None)
    if summary is None:
        detail = (err.strip().splitlines() or ["no output"])[-1]
        return None, f"exited {code} with no {_SUMMARY} line: {detail}"
    return summary, f"exited {code}" if code != 0 else None


class AutopilotCheck:
    """The autopilot step of the chief tick; remembers what the last pass was run for.

    The doorbell asks :meth:`held_events` from its own pool while a pass runs on
    another, so the state both read sits under one lock, never held across a
    file read or the pass itself."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, run: Runner = _run_pass) -> None:
        self._clock = clock
        self._run = run
        self._lock = threading.Lock()
        self._kinds: Dict[str, Optional[str]] = {}
        self._slots: SlotReading = None
        self._chief_sid = ""
        self._seen_events: FrozenSet[str] = frozenset()
        self._seen_slots: SlotReading = None
        self._last_pass: Optional[float] = None
        self._last_unknown = False
        #: The worker events and the slot reading the last *finished* pass ran for.
        self._settled_events: FrozenSet[str] = frozenset()
        self._settled_slots: SlotReading = None

    def note_reading(self, slots: SlotReading, chief_sid: Optional[str]) -> None:
        """The fallback tick's latest free slots and chief, for the next pass."""
        self._slots = slots
        self._chief_sid = chief_sid or self._chief_sid

    def _worker_names(self, inbox_dir: Path, names: Iterable[str]) -> FrozenSet[str]:
        """Those of ``names`` (root event files) whose kind the verb can close.

        Each file is read once; one claimed meanwhile, or junk, has no kind."""
        names = set(names)
        with self._lock:
            unread = names - self._kinds.keys()
        read: Dict[str, Optional[str]] = {}
        for name in unread:
            try:
                event = json.loads((inbox_dir / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                event = None
            read[name] = event.get("kind") if isinstance(event, dict) else None
        with self._lock:
            self._kinds.update(read)
            self._kinds = {name: kind for name, kind in self._kinds.items() if name in names}
            return frozenset(name for name, kind in self._kinds.items() if kind in WORKER_KINDS)

    def _worker_events(self, inbox_dir: Path) -> FrozenSet[str]:
        try:
            with os.scandir(inbox_dir) as entries:
                names = {e.name for e in entries if e.name.endswith(".json")
                         and not e.name.startswith(".") and e.is_file()}
        except FileNotFoundError:
            names = set()
        return self._worker_names(inbox_dir, names)

    def held_events(self, cfg: Any, names: Iterable[str], now_ms: int) -> FrozenSet[str]:
        """Those of the root event ``names`` the bells leave to the pass for now.

        Only with ``on``: a worker event no finished pass has seen, published
        less than :data:`HOLD_SECONDS` ago. A name with no time stamp has no age
        to bound the hold, so it is never held."""
        if autopilot_mode(cfg) != "on":
            return frozenset()
        names = set(names)
        recent = {name for name in names
                  if (match := _EVENT_STAMP.match(name)) is not None
                  and now_ms - int(match.group(1)) < HOLD_SECONDS * 1000}
        if not recent:
            return frozenset()
        # All of ``names``, not just the recent ones: the kind cache keeps exactly
        # the root's names, so a partial list would evict the rest.
        workers = self._worker_names(Path(cfg.chief_inbox_dir), names)
        with self._lock:
            settled = self._settled_events
        return frozenset((workers & recent) - settled)

    def holds_slot_ring(self, cfg: Any, slots: SlotReading) -> bool:
        """Whether free slots beside a queued row wait for a pass before they ring.

        Only with ``on``, and only until a pass has finished with this exact
        reading: the same reading after it means the drain left the slots idle."""
        if autopilot_mode(cfg) != "on" or not (slots and all(slots)):
            return False
        with self._lock:
            return slots != self._settled_slots

    def _due(self, events: FrozenSet[str], slots: SlotReading) -> Optional[str]:
        """Why a pass is worth a process now, or ``None``."""
        if events - self._seen_events:
            return f"{len(events - self._seen_events)} new worker event(s)"
        slot_reason = bool(slots and all(slots))
        if not (events or slot_reason):
            return None
        stale = self._last_pass is None or self._clock() - self._last_pass >= RECHECK_SECONDS
        if self._last_unknown and stale:
            return "retry after unknown"
        if slots and slot_reason and (slots != self._seen_slots or stale):
            return f"{slots[0]} free slot(s) while {slots[1]} plan row(s) queued"
        return None

    def step(self, cfg: Any, log: logging.Logger = logger) -> str:
        """One check: ``"off"``, ``"quiet"``, ``"done"`` or ``"unknown"``. Blocking."""
        mode = autopilot_mode(cfg)
        if mode == "off":
            return "off"
        slots = self._slots
        events = self._worker_events(Path(cfg.chief_inbox_dir))
        why = self._due(events, slots)
        if why is None:
            return "quiet"
        self._last_pass = self._clock()
        self._seen_events = events
        self._seen_slots = slots
        args = cli_args(mode, str(cfg.chief_plan_file), str(cfg.chief_inbox_dir))
        try:
            summary, unknown = outcome(*self._run(str(cfg.fleet_config_dir), args, self._chief_sid))
        except (OSError, subprocess.SubprocessError, forge.GlabError) as exc:
            summary, unknown = None, f"did not finish ({type(exc).__name__}: {exc})"
        finally:
            with self._lock:
                # Whatever the pass left of these is the chief's from now on.
                self._settled_events = events
                self._settled_slots = slots
        self._last_unknown = unknown is not None
        if unknown is not None:
            log.warning("⚠️ chief autopilot (%s, %s) unknown: %s%s", mode, why, unknown,
                        f"; {summary}" if summary else "")
            return "unknown"
        log.info("🤖 chief autopilot (%s, %s): %s", mode, why, summary)
        return "done"
