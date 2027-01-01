"""Invented readings of this PC for the throwaway instances.

The e2e gate's webapp and the design-review instance run on a real PC, so
without this their screens list its listening ports and show its CPU load: two
captures of one commit then differ, and real readings reach the screenshots.
``_disposable_serve`` installs these in place of every reader of the machine a
page renders. Each value is fixed, so a repeat capture reads the same.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from app.webapp.routers import misc
from app.webapp.routers.machine import copilot_usage
from app.webapp.routers.sessions import claude_code
from src import performance_health, private_network, remote_access, system_load
from src.clients import hub_health
from src.desktop import capture, session_kind
from src.diagnostics import PortOwner
from src.monitoring import heal_incidents, launcher_health
from src.monitoring.listeners_sampler import ListenersSampler, Reading
from src.scanner import GitStatus

_GB = 2**30
# A file that is never there: the Usage card reads "no plan cache", not this PC's.
_NO_PLAN_CACHE = Path("C:/invented/copilot-user-cache.json")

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


def machine_cpu(cfg: object) -> Dict[str, Any]:
    """In place of the hub read, so no instance shows this PC's CPU."""
    return {"state": "ok", "percent": 12, "owners": [
        {"id": "lane", "percent": 6}, {"id": "job", "percent": 1}, {"id": "app", "percent": 3},
        {"id": "other", "percent": 2}, {"id": "idle", "percent": 88}]}


class _AtOnce(ListenersSampler):
    """A port list that is there on the first read: a warming one is captured by timing."""

    def read(self) -> Reading:
        return Reading(self.scan(), None, "", 1.0)


def _listeners_sampler(app: Any) -> ListenersSampler:
    sampler = getattr(app.state, "listeners_sampler", None) or _AtOnce(lambda: misc._listener_rows(app))
    app.state.listeners_sampler = sampler
    return sampler


def git_row(project_dir: object, app_dirs: object) -> Tuple[Dict[str, Any], float]:
    """No project is a repo, so no card counts the real folders' uncommitted work."""
    return GitStatus(is_git=False, branch=None, default_branch=None, dirty=False).to_dict(), 0.0


def _usage_snapshot(app: Any) -> copilot_usage.UsageSnapshot:
    snapshot = getattr(app.state, "copilot_usage", None) or copilot_usage.UsageSnapshot(
        plan_path=lambda: _NO_PLAN_CACHE)
    app.state.copilot_usage = snapshot
    return snapshot


def install(patch: Callable[[Any, str, Any], None] = setattr) -> None:
    """Replace the readers. ``patch`` is ``monkeypatch.setattr`` in a test, so they come back."""
    patch(misc, "list_app_listeners", listeners)
    patch(claude_code, "_timed_git_status", git_row)
    patch(misc, "listener_scheme", lambda pid, port: "http")
    patch(misc, "listeners_sampler", _listeners_sampler)
    # A documentation address (RFC 5737) for the PC load sheet's IP row.
    patch(private_network, "current", lambda: "192.0.2.10")
    patch(private_network, "refresh", lambda: True)
    patch(remote_access, "interface_addresses", lambda: ("192.0.2.10",))
    patch(remote_access, "resolve", lambda name: None)
    patch(system_load, "read", load_reading)
    patch(misc, "_machine_cpu", machine_cpu)
    patch(performance_health, "agent_processes", lambda now=None: 1)
    patch(hub_health._Reader, "scan",
          lambda self: hub_health.unavailable("not_found", "a test instance has no hub"))
    patch(copilot_usage, "usage_snapshot", _usage_snapshot)
    # The checkout's own logs: this PC's forced restarts and doorbell rings.
    patch(heal_incidents, "read_known", lambda: [])
    patch(launcher_health, "doorbell_fact", lambda log, on, now: {"state": "ok", "failed": 0, "rings": 0})
    patch(session_kind, "read", lambda: "local")
    patch(capture, "list_monitors", lambda: [])
