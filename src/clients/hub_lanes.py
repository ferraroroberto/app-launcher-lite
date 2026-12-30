"""The hub-lite's lane attribution: what each session's lane uses of the machine.

One loopback read, ``GET /admin/api/machines/lanes``, answered from the hub's
memory. Turning it into a session's reading is :mod:`src.monitoring.lane_load`'s
job.
"""

from __future__ import annotations

from typing import Any

from src.clients import _loopback_http, llm

# The lane figures come from memory, so a healthy hub answers in milliseconds.
_LANES_TIMEOUT = 1.0


class HubLanesError(_loopback_http.LoopbackError):
    """The hub did not answer a lane read."""


def lanes(base_url: str) -> Any:
    return _loopback_http.request(
        "GET", f"{base_url.rstrip('/')}/admin/api/machines/lanes", error=HubLanesError,
        service="local-llm-hub-lite", timeout=_LANES_TIMEOUT, allow_empty=False,
        headers=llm.client_headers("lane-load"),
    )
