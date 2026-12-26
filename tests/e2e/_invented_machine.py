"""Invented readings of this PC for the throwaway instances.

The e2e gate's webapp and the design-review instance run on a real PC, so
without this their screens list its listening ports and show its CPU load: two
captures of one commit then differ, and real readings reach the screenshots.
``_disposable_serve`` installs these in place of every reader of the machine a
page renders. Each value is fixed, so a repeat capture reads the same.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List

from app.webapp.routers import misc
from src import performance_health, system_load
from src.clients import hub_health
from src.desktop import capture, session_kind
from src.diagnostics import PortOwner

_GB = 2**30

# (pid, port, folder) of each invented app server; the folder names its row.
_APPS = ((4101, 8601, "demo-dashboard"), (4102, 8602, "demo-reports"))


def listeners() -> List[PortOwner]:
    return [
        PortOwner(pid=pid, port=port, name="python.exe", cwd=f"C:/invented/{folder}",
                  cmdline=["python.exe", "-m", "demo"], addresses=("0.0.0.0",))
        for pid, port, folder in _APPS
    ]


def load_reading(now: object = None) -> Dict[str, Any]:
    return {
        "level": system_load.LEVEL_NORMAL, "reason": None, "cpu_percent": 12.0,
        "memory": {"used_bytes": 8 * _GB, "total_bytes": 32 * _GB, "percent": 25.0},
        "top": [{"name": "python (demo)", "cores": 0.6, "count": 2, "owner": "demo-dashboard"}],
        "other_cores": 0.4, "cores": 8, "age_seconds": 1.0,
    }


def install(patch: Callable[[Any, str, Any], None] = setattr) -> None:
    """Replace the readers. ``patch`` is ``monkeypatch.setattr`` in a test, so they come back."""
    patch(misc, "list_app_listeners", listeners)
    patch(misc, "listener_scheme", lambda pid, port: "http")
    patch(system_load, "read", load_reading)
    patch(performance_health, "agent_processes", lambda now=None: 1)
    patch(hub_health._Reader, "scan",
          lambda self: hub_health.unavailable("not_found", "a test instance has no hub"))
    patch(session_kind, "read", lambda: "local")
    patch(capture, "list_monitors", lambda: [])
