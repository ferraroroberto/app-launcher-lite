"""How a chief ring's outcome reads in ``chief-doorbell.log``, and back out of it.

The doorbell (``app/webapp/chief_doorbell.py``) writes one line per ring and one per
skip reason; the lane wake trail and the health light read those lines. The words both
sides rely on, and the plain reason a failed or skipped ring carries, are declared here
so they cannot drift.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from src.clients.session import INPUT_DEFERRED

RANG = re.compile(r"chief (?:doorbell|fallback) rang, (?:submit confirmed|chief started a turn)")
RING_LOST = re.compile(r"chief (?:doorbell|fallback) ring (?:not delivered|failed)")
_SKIPPED = re.compile(r"chief doorbell skip: (?P<reason>.*?)(?: \(idle=.*)?$")
_FALLBACK_SKIP = "fallback "
_NOT_IDLE = re.compile(r"chief not idle \((?P<status>[^)]*)\)")
#: Steps on the way to a ring or after one: they say nothing about why mail waits.
PASSING_SKIPS = frozenset({"debouncing", "backing off after ring", "mailbox empty"})
_WHY = re.compile(r" why=\[(?P<why>[^\]]*)\]")
_AFTER = re.compile(r" after=(?P<seconds>\d+)s ")
#: A line that carries no ``why``: the host never confirms a line this short, so
#: its verdict alone says nothing about whether the ring landed.
_UNSETTLED = "submit_state=unconfirmed delivered=True reason=unverified"

HOST_OLDER = "the session host is older than the webapp: restart it"
NO_TURN = "typed, but the chief started no turn"
UNREADABLE = "typed, but the chief could not be read afterwards"
NOT_SETTLED = "typed, but the session host could not confirm it"

_BY_STATUS = {
    403: "the session host refused the call",
    404: "the session host no longer has the chief's session",
    409: "the chief is not accepting input",
    503: "the session host did not answer",
    504: "the session host took the line and never answered",
}
#: Statuses that say something about the chief or the connection, not the host's build.
_NOT_THE_BUILD = frozenset({409, 503, 504})


def _with_build(why: str, freshness: str) -> str:
    return f"{why}; {HOST_OLDER}" if freshness == "stale-relevant" else why


def refused_why(exc: Any, freshness: str) -> str:
    """The plain reason for a ring the session host refused or never answered."""
    if getattr(exc, "not_ready", False):
        return "the chief is still starting"
    if getattr(exc, "needs_folder_trust", False):
        return "the chief is waiting for its folder to be trusted"
    status = getattr(exc, "status", None)
    why = _BY_STATUS.get(status, f"the session host answered with error {status}")
    return why if status in _NOT_THE_BUILD else _with_build(why, freshness)


def undelivered_why(body: Dict[str, Any], freshness: str) -> str:
    """The plain reason for a ring the session host took but did not see submitted."""
    if "submit_state" not in body or "delivered" not in body:
        return _with_build("the session host sent no delivery verdict", freshness)
    if body["submit_state"] == "not_submitted":
        return "typed, but the chief did not take the Enter"
    if body.get("reason") == INPUT_DEFERRED:
        return "typed, but still waiting for the chief to settle"
    return NOT_SETTLED


def read_why(line: str) -> Optional[str]:
    """The plain reason on a lost ring's line, or ``None`` when it carries none."""
    if found := _WHY.search(line):
        return found["why"]
    return NOT_SETTLED if _UNSETTLED in line else None


def skip_reason(line: str) -> Optional[str]:
    """The doorbell's own skip reason on a log line; ``None`` for any other line, the
    fallback ring's skips among them."""
    found = _SKIPPED.search(line)
    if found is None or found["reason"].startswith(_FALLBACK_SKIP):
        return None
    return found["reason"]


def plain_skip(reason: str) -> str:
    """A skip reason as the Board and the trail word it."""
    if reason == "off":
        return "the doorbell is off"
    if found := _NOT_IDLE.fullmatch(reason):
        return f"chief read as {found['status']}"
    return reason


def sent_at(at: datetime, line: str) -> datetime:
    """When a ring was typed: its line is stamped once the outcome is known."""
    found = _AFTER.search(line)
    return at - timedelta(seconds=int(found["seconds"])) if found else at
