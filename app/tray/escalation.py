"""The step after a self-heal restart that did not bring the webapp back.

:class:`Escalation` watches one incident, from the first self-heal restart to the
webapp answering again. When that restart raised, or the webapp still does not
answer :data:`ESCALATE_AFTER_S` after it, the tray force-restarts the webapp once:
it kills the one process it launched and starts a fresh one. The incident leaves
dated lines in ``webapp/watchdog.log``, one record in
:mod:`src.monitoring.heal_incidents` and one alert.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional, Tuple

from app.tray.self_heal import RestartBudget, failure_detail
from app.tray.watchdog import DEFAULT_STARTUP_WINDOW_S
from app.webapp.manager import HEALTH_BOUND_NOT_ANSWERING, HEALTH_DOWN
from src.monitoring import heal_incidents

# A webapp may take this long to boot on a slow PC, so killing it sooner could cut
# off a start that was about to succeed.
ESCALATE_AFTER_S = DEFAULT_STARTUP_WINDOW_S

_SAW = {
    HEALTH_BOUND_NOT_ANSWERING: "not answering",
    HEALTH_DOWN: "down",
}


@dataclass(frozen=True)
class ForcedRestart:
    """What a forced restart did: the pids, and whether the webapp answered within the wait."""

    stopped_pid: Optional[int]
    started_pid: Optional[int]
    came_back: bool
    waited_s: float


def duration(seconds: float) -> str:
    return f"{seconds:.0f}s" if seconds < 90 else f"{seconds / 60:.0f} min"


class Escalation:
    """At most one forced restart per incident, inside the self-heal's hourly cap.

    ``force`` does the restart; ``alert(key, title, body)`` sends the one
    notification. Everything runs on the watchdog's thread.
    """

    def __init__(
        self,
        force: Callable[[], ForcedRestart],
        budget: RestartBudget,
        log: Callable[[str], None],
        alert: Callable[[str, str, str], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._force = force
        self._budget = budget
        self._log = log
        self._alert = alert
        self._clock = clock
        self._reset()

    def _reset(self) -> None:
        self._restarted_at: Optional[float] = None
        self._error: Optional[BaseException] = None
        self._done = False
        self._came_back = False
        self._deferral_logged = False

    def restarted(self, error: Optional[BaseException]) -> None:
        """A self-heal restart ran, and raised ``error`` if it failed."""
        self._restarted_at = self._clock()
        self._error = error

    def due(self) -> bool:
        if self._done or self._restarted_at is None:
            return False
        return self._error is not None or self._clock() - self._restarted_at >= ESCALATE_AFTER_S

    def run(self, health: str, failing_for_s: float) -> bool:
        """Force the restart a :meth:`due` incident is owed, if the hourly cap allows; True when it ran."""
        if self._error is not None:
            trigger = "restart failed"
        else:
            waited = self._clock() - (self._restarted_at or 0.0)
            trigger = f"still not answering {duration(waited)} after a restart"
        capped = self._budget.cap_reason()
        if capped is not None:
            if not self._deferral_logged:
                self._deferral_logged = True
                self._log(f"FORCE-RESTART webapp deferred ({trigger}): {capped}")
            return False
        self._done = True
        self._budget.record()
        saw = f"{_SAW.get(health, health)} for {duration(failing_for_s)}"
        # Read before the spawn: a fresh webapp's log pushes the older dump out.
        stall = heal_incidents.last_stall_frame()
        self._log(f"FORCE-RESTART webapp starting (trigger: {trigger}; {saw})")
        outcome, stopped, started = self._attempt()
        error = "" if self._error is None else f"{type(self._error).__name__}: {self._error}"
        at = datetime.now().astimezone().isoformat(timespec="seconds")
        heal_incidents.add({
            "at": at, "saw": saw, "trigger": trigger, "error": heal_incidents.clip(error),
            "stall": stall, "stopped_pid": stopped, "started_pid": started,
            "came_back": self._came_back, "outcome": outcome,
        })
        self._alert(at, "Launcher Lite webapp force-restarted", f"{outcome} ({saw}; {trigger})")
        return True

    def _attempt(self) -> Tuple[str, Optional[int], Optional[int]]:
        """Run the forced restart; its outcome in words and the two pids."""
        try:
            done = self._force()
        except Exception as exc:  # noqa: BLE001 — recorded and alerted, never raised into the watchdog thread
            self._log(f"FORCE-RESTART webapp failed: {failure_detail(exc)}")
            return heal_incidents.clip(f"Failed: {type(exc).__name__}: {exc}"), None, None
        self._came_back = done.came_back
        took = duration(done.waited_s)
        self._log(
            f"FORCE-RESTART webapp stopped pid {done.stopped_pid or 'none'}, "
            f"started pid {done.started_pid or 'none'}, "
            + (f"came back in {took}" if done.came_back else f"no answer after {took}")
        )
        outcome = f"Came back in {took}" if done.came_back else f"No answer after {took}"
        return outcome, done.stopped_pid, done.started_pid

    def recovered(self) -> bool:
        """The webapp answers: close the incident. True when its alert already said so."""
        told = self._done and self._came_back
        if self._done and not self._came_back:
            heal_incidents.amend_last(came_back=True, outcome=f"Answering again at {datetime.now():%H:%M}")
        self._reset()
        return told
