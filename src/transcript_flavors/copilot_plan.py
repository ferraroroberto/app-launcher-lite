"""The plan a Copilot CLI lane has stopped on, read from its ``events.jsonl``.

In plan mode Copilot ends its planning turn by calling ``exit_plan_mode``: a
``tool.execution_start`` whose arguments carry ``summary`` (a bullet list) and
``recommendedAction``, and whose answer is a ``human_response.recorded`` event
(``responseKind: exit_plan_mode``). The turn stays open until a person picks an
option on the terminal, so no ``agentStop`` fires and the hooks leave the lane
``working``; the log is the only witness. Probed live on Copilot CLI 1.0.128.

A call that is not provably the one waiting reads as no plan: a tail that holds
two, or a log that shows the answer, is never offered for approval.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Dict, Optional

from src.transcript_flavors.copilot_turn import event_owner

#: Copilot's tool for handing a finished plan to a person.
PLAN_TOOL = "exit_plan_mode"

# The card shows a few bullets, not the plan file: the whole plan is in the session.
SUMMARY_CAP = 600


@dataclass(frozen=True)
class PendingPlan:
    """The ``exit_plan_mode`` call a turn is left waiting on."""

    call_id: str
    summary: str


def _summary(arguments: object) -> str:
    raw = arguments.get("summary") if isinstance(arguments, dict) else None
    text = "\n".join(line.strip() for line in str(raw or "").splitlines() if line.strip())
    return text if len(text) <= SUMMARY_CAP else text[: SUMMARY_CAP - 1].rstrip() + "…"


def pending_plan(tail: str) -> Optional[PendingPlan]:
    """The one ``exit_plan_mode`` call an ``events.jsonl`` tail leaves waiting, or ``None``.

    A recorded answer or a completed call closes it, so does a later prompt or
    an abort. A sub-agent's events (:func:`event_owner`) are not the session's:
    neither its prompt nor its own call counts. Two calls
    waiting at once is ``None``: nothing here says which one the screen shows.
    """
    waiting: Dict[str, str] = {}
    for line in tail.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue  # the torn first line of a tail, or a torn last write
        data = event.get("data") if isinstance(event, dict) else None
        if not isinstance(data, dict) or event_owner(event):
            continue
        kind = event.get("type")
        call = str(data.get("toolCallId") or "")
        if kind in ("user.message", "abort"):
            waiting.clear()
        elif kind == "tool.execution_start" and data.get("toolName") == PLAN_TOOL and call:
            waiting[call] = _summary(data.get("arguments"))
        elif kind in ("tool.execution_complete", "human_response.recorded"):
            waiting.pop(call, None)
    if len(waiting) != 1:
        return None
    call_id, summary = next(iter(waiting.items()))
    return PendingPlan(call_id=call_id, summary=summary)
