"""The progress of a long run a person is watching.

Sync all and the History refresh both take long enough on a phone that a bare
hourglass reads as stuck. A run records how many items are done, the one most
recently started and a result per item, so the page can count along and then
report. Both screens read the same fields (``run``, ``state``, ``done``,
``total``, ``current``, ``results``, ``error``, ``started_at``,
``finished_at``).

It lives in memory only: it describes the run in flight (or the last one), not
anything worth saving, and a restart forgets it. Workers write from their own
threads and a reader gets a copy. Where several workers run at once,
``current`` is the item that started last, not the only one in flight.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

IDLE = "idle"
RUNNING = "running"
DONE = "done"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _record(run: int, state: str, total: Optional[int], started_at: Optional[str]) -> Dict[str, Any]:
    return {
        "run": run, "state": state, "done": 0, "total": total, "current": None,
        "results": [], "error": None, "started_at": started_at, "finished_at": None,
    }


def idle_run() -> Dict[str, Any]:
    """The placeholder for a screen that shows a run before the first one."""
    return _record(0, IDLE, None, None)


class RunProgress:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._state: Optional[Dict[str, Any]] = None

    def begin(self, total: Optional[int] = None, *, results: Iterable[Dict[str, Any]] = (),
              items: Optional[Iterable[Dict[str, Any]]] = None) -> None:
        """Start a run, replacing the last one; ``total`` is None until it is counted.

        ``results`` are an earlier run's, kept in this one's report and not counted in ``done``.
        ``items``, when given, names what the run walks; the snapshot has the key only then.
        """
        with self._lock:
            self._seq += 1
            self._state = _record(self._seq, RUNNING, total, _now())
            self._state["results"] = [dict(r) for r in results]
            if items is not None:
                self._state["items"] = [dict(i) for i in items]

    def counted(self, total: int) -> None:
        """The run's items are now known, for a run begun before they were."""
        with self._lock:
            if self._state is not None:
                self._state["total"] = total

    def started(self, name: str, step: str = "") -> None:
        """A worker picked ``name`` up: it is the item shown while it runs.

        ``step`` says what it is doing; the snapshot has a ``step`` only while there is one, with
        ``step_at``, when it began. Saying the same step of the same item again keeps that time.
        """
        with self._lock:
            if self._state is not None:
                same = (self._state["current"], self._state.get("step")) == (name, step)
                since = self._state.get("step_at") if same else None
                self._state["current"] = name
                self._state.pop("step", None)
                self._state.pop("step_at", None)
                if step:
                    self._state.update(step=step, step_at=since or _now())

    def record(self, result: Dict[str, Any]) -> None:
        """An item finished, with its outcome."""
        with self._lock:
            if self._state is not None:
                self._state["results"].append(dict(result))
                self._state["done"] += 1

    def finish(self, error: Optional[str] = None) -> None:
        """Close the run; ``error`` is set only when the run itself stopped."""
        with self._lock:
            if self._state is not None:
                self._state.update(state=DONE, current=None, error=error, finished_at=_now())
                self._state.pop("step", None)
                self._state.pop("step_at", None)

    def snapshot(self) -> Optional[Dict[str, Any]]:
        """The running or last run, or None before the first one."""
        with self._lock:
            if self._state is None:
                return None
            return {**self._state, "results": [dict(r) for r in self._state["results"]]}
