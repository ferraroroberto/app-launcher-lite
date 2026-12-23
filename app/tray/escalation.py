"""The step after a self-heal restart that did not bring the webapp back.

:class:`Escalation` watches one incident, from the first self-heal restart to the
webapp answering again. When that restart raised, or the webapp still does not
answer :data:`ESCALATE_AFTER_S` after it, the tray force-restarts the webapp once:
it kills the one process it launched and starts a fresh one. The incident leaves
dated lines in ``webapp/watchdog.log``, one record in
:mod:`src.monitoring.heal_incidents` and one alert. The record names the likely cause,
from the evidence captured before each restart and again when the forced one did not help.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Optional, Tuple

from app.tray.self_heal import ReplacementExited, RestartBudget, failure_detail
from app.tray.watchdog import DEFAULT_STARTUP_WINDOW_S
from app.webapp.manager import HEALTH_BOUND_NOT_ANSWERING, HEALTH_DOWN
from src.monitoring import failure_cause, heal_incidents
from src.monitoring.failure_cause import duration
from src.monitoring.failure_evidence import CpuTrail

logger = logging.getLogger(__name__)

# A webapp may take this long to boot on a slow PC, so killing it sooner could cut
# off a start that was about to succeed.
ESCALATE_AFTER_S = DEFAULT_STARTUP_WINDOW_S

#: The evidence bundles of one record, oldest first.
BEFORE_RESTART = "before the restart"
BEFORE_FORCED_RESTART = "before the forced restart"
AFTER_FORCED_RESTART = "after the forced restart"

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


class Escalation:
    """At most one forced restart per incident, inside the self-heal's hourly cap.

    ``force`` does the restart; ``alert(key, title, body)`` sends the one
    notification; ``capture(since, busy_for_s)`` reads the evidence now. Everything runs
    on the watchdog's thread.
    """

    def __init__(
        self,
        force: Callable[[], ForcedRestart],
        budget: RestartBudget,
        log: Callable[[str], None],
        alert: Callable[[str, str, str], None],
        capture: Callable[[datetime, float], Dict[str, Any]],
        clock: Callable[[], float] = time.monotonic,
        cpu: Optional[CpuTrail] = None,
    ) -> None:
        self._force = force
        self._budget = budget
        self._log = log
        self._alert = alert
        self._capture = capture
        self._clock = clock
        self._cpu = cpu or CpuTrail()
        self._reset()

    def _reset(self) -> None:
        self._restarted_at: Optional[float] = None
        self._error: Optional[BaseException] = None
        self._done = False
        self._came_back = False
        self._deferral_logged = False
        self._since: Optional[datetime] = None
        self._evidence: Dict[str, Dict[str, Any]] = {}
        self._cpu.reset()

    def failing(self, failing_for_s: float) -> None:
        """One more failed probe of an incident that began ``failing_for_s`` ago."""
        self._cpu.note()
        if self._since is None:
            self._since = datetime.now() - timedelta(seconds=failing_for_s)

    def before_restart(self) -> None:
        """The self-heal is about to restart the webapp: keep what it looked like while failing."""
        if BEFORE_RESTART in self._evidence:
            return
        cause = failure_cause.classify(self._look(BEFORE_RESTART))
        self._log(f"EVIDENCE before the restart: {cause.text}")

    def _look(self, moment: str) -> Dict[str, Any]:
        try:
            seen = self._capture(self._since or datetime.now(), self._cpu.busy_for_s())
        except Exception as exc:  # noqa: BLE001 -- a restart never waits on its own evidence
            logger.warning(f"⚠️ restart evidence not captured: {type(exc).__name__}: {exc}")
            seen = {}
        self._evidence[moment] = seen
        # A stall dumped from here on belongs to the webapp the next restart starts.
        self._since = datetime.now()
        return seen

    def _cause(self) -> failure_cause.Cause:
        """Why the webapp stopped answering: the earliest evidence that settles it."""
        causes = [failure_cause.classify(seen) for seen in self._evidence.values()]
        return next((c for c in causes if c.code != failure_cause.UNKNOWN), causes[0])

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
            trigger = f"first restart did not help in {duration(waited)}"
        capped = self._budget.cap_reason()
        if capped is not None:
            if not self._deferral_logged:
                self._deferral_logged = True
                self._log(f"FORCE-RESTART webapp deferred ({trigger}): {capped}")
            return False
        self._done = True
        self._budget.record()
        saw = f"{_SAW.get(health, health)} for {duration(failing_for_s)}"
        # Both read before the spawn: a fresh webapp's log pushes the older one out.
        still = failure_cause.still_failing(self._look(BEFORE_FORCED_RESTART))
        if self._error is None:
            trigger = f"{trigger}: {still}"
        stall = heal_incidents.last_stall_frame()
        self._log(f"FORCE-RESTART webapp starting (trigger: {trigger}; {saw})")
        outcome, stopped, started = self._attempt()
        if not self._came_back:
            still = failure_cause.still_failing(self._look(AFTER_FORCED_RESTART))
            self._log(f"FORCE-RESTART webapp still failing: {still}")
        cause = self._cause()
        self._log(f"FORCE-RESTART webapp likely cause: {cause.text}")
        error = "" if self._error is None else f"{type(self._error).__name__}: {self._error}"
        at = datetime.now().astimezone().isoformat(timespec="seconds")
        heal_incidents.add({
            "at": at, "saw": saw, "trigger": trigger, "error": heal_incidents.clip(error),
            "stall": stall, "stopped_pid": stopped, "started_pid": started,
            "came_back": self._came_back, "outcome": outcome,
            "cause": cause.text, "cause_code": cause.code,
            "still": "" if self._came_back else still, "evidence": self._evidence,
        })
        self._alert(at, "Launcher Lite webapp force-restarted", f"{outcome}. {cause.text} ({saw}; {trigger})")
        return True

    def _attempt(self) -> Tuple[str, Optional[int], Optional[int]]:
        """Run the forced restart; its outcome in words and the two pids."""
        try:
            done = self._force()
        except Exception as exc:  # noqa: BLE001 — recorded and alerted, never raised into the watchdog thread
            if not isinstance(exc, ReplacementExited):
                self._budget.uncount_last()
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
