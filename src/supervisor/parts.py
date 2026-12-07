"""The probes behind each supervised part.

* **Session host**: ``GET /healthz`` on its loopback port. A refused
  connection or an error answer is ``down``; a timeout is ``unknown``, since a
  host busy spawning a PTY answers late without being dead. It has no restart
  recipe here: restarting it ends every live session, so the owner runs
  :data:`SESSION_HOST_RECOVER` after reading the flag.
"""

from __future__ import annotations

import requests

from src.clients import _loopback_http
from src.clients import session as session_client
from src.supervisor import DOWN, OK, UNKNOWN, Probe

SESSION_HOST_ID = "session-host"
SESSION_HOST_LABEL = "Session host"
SESSION_HOST_RECOVER = (
    r".venv\Scripts\python.exe -m src.launching.ps_script "
    r"scripts\restart-session-host.ps1 -Confirm"
)
# A healthy host answers /healthz in milliseconds; a host past this is busy
# or wedged, which the probe cannot tell apart, so it reads as unknown.
_PROBE_TIMEOUT = 3.0


def probe_session_host(port: int) -> Probe:
    """The session host's state from one ``/healthz`` call. Blocking."""
    try:
        resp = _loopback_http.pooled_request(
            "GET", session_client.base_url(port) + "/healthz", timeout=_PROBE_TIMEOUT
        )
    except requests.Timeout:
        return Probe(UNKNOWN, f"no answer within {_PROBE_TIMEOUT:.0f}s")
    except requests.RequestException as exc:
        return Probe(DOWN, f"not reachable ({type(exc).__name__})")
    if resp.status_code != 200:
        return Probe(DOWN, f"answered HTTP {resp.status_code}")
    return Probe(OK, "answering")
