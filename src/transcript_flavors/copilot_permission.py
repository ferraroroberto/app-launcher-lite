"""The permission prompts a Copilot CLI lane is left waiting on, read from its ``events.jsonl``.

A tool call that needs approval is logged as ``permission.requested`` (a
``requestId``, the ``permissionRequest`` with its ``kind``, ``intention`` and the
file, URL or command it concerns) and closed by ``permission.completed`` with
the same ``requestId`` once a person answers on the terminal. The turn stays
open meanwhile, so no ``agentStop`` fires and the log is the only witness.
Probed live on Copilot CLI 1.0.128. Under ``--autopilot`` a request is closed in
the same millisecond (``denied-no-approval-rule-and-could-not-request-from-user``)
or never asked, so it is never left waiting.

A request that is not provably the one waiting reads as none: a tail holding two
open requests, or one a later prompt or abort left behind, is never offered for
a tap.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Dict, List, Optional

from src.transcript_flavors.copilot_turn import event_owner

# A request names its tool call's `kind`; this is the card's own cap on what it repeats.
WHAT_CAP = 200


@dataclass(frozen=True)
class PendingPermission:
    """One ``permission.requested`` the log shows no answer to."""

    request_id: str
    #: The dialog's own title row (``Run the requested Python command``): what the screen is matched on.
    intention: str
    #: ``intention`` plus the file's base name, or the request's kind: what the card says it waits on.
    #: Never a path or a command line, which are neither short enough for a phone row nor safe to repeat.
    what: str


def _what(request: Dict[str, object]) -> PendingPermission:
    intention = str(request.get("intention") or "").strip()
    label = intention or str(request.get("kind") or "").strip()
    name = os.path.basename(str(request.get("fileName") or "").replace("\\", "/"))
    text = f"{label} {name}".strip()
    if len(text) > WHAT_CAP:
        text = text[: WHAT_CAP - 1].rstrip() + "…"
    return PendingPermission(request_id="", intention=intention, what=text)


def open_permissions(tail: str) -> List[PendingPermission]:
    """The requests an ``events.jsonl`` tail leaves unanswered, oldest first.

    A ``permission.completed`` with the request's id closes it; a later prompt
    or an abort closes every one, because the turn they belonged to is over. A
    sub-agent's prompt or abort (:func:`event_owner`) ends no turn of the
    session's; its requests still wait on a person, so they are listed.
    """
    waiting: Dict[str, PendingPermission] = {}
    for line in tail.splitlines():
        if "permission." not in line and "user.message" not in line and "abort" not in line:
            continue  # most lines are model and tool payloads: skip them before parsing
        try:
            event = json.loads(line)
        except ValueError:
            continue  # the torn first line of a tail, or a torn last write
        data = event.get("data") if isinstance(event, dict) else None
        if not isinstance(data, dict):
            continue
        kind = event.get("type")
        request_id = str(data.get("requestId") or "")
        if kind in ("user.message", "abort"):
            if not event_owner(event):
                waiting.clear()
        elif kind == "permission.requested" and request_id:
            request = data.get("permissionRequest")
            if not isinstance(request, dict):
                waiting.clear()  # a request we cannot read may be the newest: claim nothing
                continue
            asked = _what(request)
            waiting[request_id] = PendingPermission(request_id, asked.intention, asked.what)
        elif kind == "permission.completed":
            waiting.pop(request_id, None)
    return list(waiting.values())


def pending_permission(tail: str) -> Optional[PendingPermission]:
    """The one request a tail leaves waiting, ``None`` when there is none or more than one.

    Two open at once leave nothing saying which one the screen shows.
    """
    waiting = open_permissions(tail)
    return waiting[0] if len(waiting) == 1 else None
