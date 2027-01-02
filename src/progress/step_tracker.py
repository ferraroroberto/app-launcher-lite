"""A watched run whose items each go through the same few steps.

The run's snapshot gains ``items``, one per thing it walks: ``{id, name, steps}``. A step is ``{key,
label, state, started_at, finished_at, reason}`` and its state is ``waiting``, ``running``, ``done``,
``failed``, ``unknown`` (it ran, and how it ended was not established) or ``not-run``. Closing an item,
or the run, settles every step that is still open, so nothing reads as running once its run is over.
"""

from __future__ import annotations

import copy
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from src.progress.run_tracker import RunProgress, _now

WAITING, RUNNING, DONE, FAILED, UNKNOWN, NOT_RUN = "waiting", "running", "done", "failed", "unknown", "not-run"


def plan_item(item_id: str, name: str, steps: Sequence[Tuple[str, str]]) -> Dict[str, Any]:
    """An item none of whose ``(key, label)`` steps has started."""
    return {"id": item_id, "name": name, "steps": [
        {"key": key, "label": label, "state": WAITING, "started_at": None, "finished_at": None, "reason": ""}
        for key, label in steps]}


def _settle(item: Dict[str, Any], reason: str) -> None:
    for step in item["steps"]:
        if step["state"] == RUNNING:
            step.update(state=UNKNOWN, finished_at=_now(), reason=reason)
        elif step["state"] == WAITING:
            step["state"] = NOT_RUN


class StepProgress(RunProgress):
    def planned(self, items: List[Dict[str, Any]]) -> None:
        """The run's items are now known, each made by :func:`plan_item`."""
        self.counted(len(items))
        with self._lock:
            if self._state is not None:
                self._state["items"] = copy.deepcopy(items)

    def _item(self, item_id: str) -> Optional[Dict[str, Any]]:
        items = (self._state or {}).get("items", [])
        return next((item for item in items if item["id"] == item_id), None)

    def mark(self, item_id: str, key: str, state: str, reason: str = "") -> None:
        """Move one step to ``state``, with the time it began or ended."""
        with self._lock:
            item = self._item(item_id)
            for step in item["steps"] if item else ():
                if step["key"] == key:
                    step.update(state=state, reason=reason)
                    step["started_at" if state == RUNNING else "finished_at"] = _now()

    def close_item(self, item_id: str) -> None:
        """The item is over: a step it never reached was not run."""
        with self._lock:
            item = self._item(item_id)
            if item:
                _settle(item, "it stopped before this step gave a result")

    def finish(self, error: Optional[str] = None) -> None:
        with self._lock:
            for item in (self._state or {}).get("items", []):
                _settle(item, error or "the run ended before this step gave a result")
        super().finish(error)

    def snapshot(self) -> Optional[Dict[str, Any]]:
        snap = super().snapshot()
        if snap is None or "items" not in snap:
            return snap
        with self._lock:
            return {**snap, "items": copy.deepcopy(snap["items"])}


class StepEnd:
    """How a step that ran to its end came out; ``done`` unless its body says otherwise."""

    def __init__(self) -> None:
        self.state, self.reason = DONE, ""

    def set(self, state: str, reason: str = "") -> None:
        self.state, self.reason = state, reason


class ItemSteps:
    """One item's steps, each written to the run as it begins and as it ends."""

    def __init__(self, progress: StepProgress, item_id: str, labels: Dict[str, str]) -> None:
        self._progress, self._id, self._labels = progress, item_id, labels

    @contextmanager
    def step(self, key: str) -> Iterator[StepEnd]:
        """Run the body as step ``key``; an exception leaves the step failed, with its words, and goes on up."""
        end = StepEnd()
        self._progress.started(self._id, self._labels[key])
        self._progress.mark(self._id, key, RUNNING)
        try:
            yield end
        except Exception as exc:
            self._progress.mark(self._id, key, FAILED, str(exc))
            raise
        self._progress.mark(self._id, key, end.state, end.reason)
