"""A self-heal restart that fails or does not help ends in one forced restart, recorded and alerted.

The webapps are real child processes: one holds the port and never answers, the other answers
``/healthz`` and runs the real Prevent lock loop on fakes, from the config file it is started with.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterable, List

import pytest

from app.tray import tray
from app.tray.escalation import ESCALATE_AFTER_S, Escalation, ForcedRestart
from app.tray.self_heal import WEDGE_GRACE_PROBES, RestartBudget, SelfHealer
from app.tray.watchdog import RespawnGuard
from app.webapp import manager as manager_mod
from app.webapp.manager import (
    HEALTH_BOUND_NOT_ANSWERING,
    WebappManager,
    WebappManagerConfig,
)
from src import diagnostics_bundle
from src.monitoring import (
    failure_cause,
    failure_evidence,
    heal_incidents,
    network_check,
    webapp_stderr,
)
from src.subprocess_flags import NO_WINDOW
from src.webapp_config import load_webapp_config

ROOT = Path(__file__).resolve().parents[3]
DUE = 3 + WEDGE_GRACE_PROBES

_WEDGED = """
import socket, sys, time
held = socket.create_server(("127.0.0.1", int(sys.argv[1])))
time.sleep(120)
"""

_SERVING = """
import asyncio, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from src.desktop.prevent_lock import PreventLock, tick_forever
from src.webapp_config import load_webapp_config

class Healthz(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers()
    def log_message(self, *args): pass

class Pointer:
    def send(self, events):
        Path(sys.argv[3]).write_text("nudged")
        return len(events)

threading.Thread(target=HTTPServer(("127.0.0.1", int(sys.argv[1])), Healthz).serve_forever, daemon=True).start()
held = SimpleNamespace(acquire=lambda: True, release=lambda: None)
app = SimpleNamespace(state=SimpleNamespace(webapp_config=load_webapp_config(Path(sys.argv[2]))))
asyncio.run(tick_forever(app, PreventLock(injector=Pointer(), idle_probe=lambda: None, keep_awake=held)))
"""


def _until(check: Callable[[], bool], failure: str) -> None:
    deadline = time.monotonic() + 30
    while not check():
        assert time.monotonic() < deadline, failure
        time.sleep(0.05)


class _Tray:
    """The tray's heal wiring over a real manager; ``webapps`` is what each start launches."""

    def __init__(self, tmp_path: Path, monkeypatch, webapps: List[str]) -> None:
        self.now = 0.0
        self.alerts: List[str] = []
        self.logs = tmp_path / "webapp"
        self.config = tmp_path / "webapp_config.json"
        self.config.write_text('{"prevent_lock": true}', encoding="utf-8")
        self.nudged = tmp_path / "nudged"
        with socket.create_server(("127.0.0.1", 0)) as probe:
            port = probe.getsockname()[1]
        monkeypatch.setattr(tray, "WATCHDOG_LOG", self.logs / "watchdog.log")
        monkeypatch.setattr(tray, "_notify", lambda *_a: None)
        monkeypatch.setattr(tray, "_reclaim_port", lambda _p: pytest.fail("nothing but our own child is stopped"))
        monkeypatch.setattr(tray, "FORCED_READY_POLL_S", 0.1)
        monkeypatch.setattr(tray, "_session_host_port", lambda: port)
        monkeypatch.setattr(network_check, "check", lambda _name: {"state": "up"})
        monkeypatch.setattr(failure_evidence, "ANSWER_TIMEOUT_S", 0.3)
        monkeypatch.setattr(failure_evidence, "SAMPLE_S", 0.05)
        monkeypatch.setattr(failure_cause, "BUSY_PERCENT", 101.0)  # the gate itself loads this PC
        monkeypatch.setattr(failure_cause, "LOW_FREE_PERCENT", -1.0)
        monkeypatch.setattr(webapp_stderr, "LOG_PATH", self.logs / "webapp-stderr.log")
        monkeypatch.setattr(heal_incidents, "INCIDENTS_FILE", self.logs / "heal-incidents.json")
        monkeypatch.setattr(manager_mod, "check_tailscale_cert", lambda: None)
        app = self.app = tray.TrayApp.__new__(tray.TrayApp)
        app.manager = WebappManager(WebappManagerConfig(host="127.0.0.1", port=port, request_timeout_seconds=0.2))
        starts = iter(webapps)
        monkeypatch.setattr(app.manager, "_build_command", lambda: [
            sys.executable, "-c", next(starts), str(port), str(self.config), str(self.nudged)])
        app.watchdog_stop = threading.Event()
        app.respawn_guard = RespawnGuard(tray._wd_log)
        budget = RestartBudget(clock=lambda: self.now)
        app.webapp_healer = SelfHealer("webapp", app._restart_webapp_for_heal, budget, tray._wd_log)
        app.escalation = Escalation(app._force_restart_webapp, budget, tray._wd_log,
                                    lambda _key, _title, body: self.alerts.append(body),
                                    app._capture_evidence, lambda: self.now)
        # The webapp that wedges: started before the incident, past its startup window.
        app.manager.start(wait=False)
        _until(app.manager.is_port_in_use, "the first webapp never held its port")

    def prevent_lock_runs_again(self) -> None:
        _until(self.nudged.exists, "the restarted webapp never ran the Prevent lock loop")
        assert self.config.read_text(encoding="utf-8") == '{"prevent_lock": true}'
        assert load_webapp_config(self.config).prevent_lock is True


@pytest.fixture
def make_tray(tmp_path, monkeypatch):
    made: List[_Tray] = []

    def _make(webapps: List[str]) -> _Tray:
        made.append(_Tray(tmp_path, monkeypatch, webapps))
        return made[-1]

    yield _make
    for world in made:
        world.app.manager.kill_child()


def test_a_webapp_that_still_does_not_answer_is_force_restarted_once(make_tray, tmp_path):
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], creationflags=NO_WINDOW)
    try:
        world = make_tray([_WEDGED, _WEDGED, _SERVING])
        app = world.app
        app._heal_webapp(DUE)
        _until(app.manager.is_port_in_use, "the healed webapp never held its port")
        wedged = app.manager.child_pid()
        world.now = ESCALATE_AFTER_S - 1
        app._heal_webapp(DUE + 4)
        assert app.manager.child_pid() == wedged and world.alerts == []

        world.now = ESCALATE_AFTER_S
        app._heal_webapp(DUE + 5)
        assert app.manager.child_pid() not in (None, wedged)
        assert bystander.poll() is None
        [incident] = heal_incidents.read()
        assert incident["came_back"] is True
        assert (incident["stopped_pid"], incident["started_pid"]) == (wedged, app.manager.child_pid())
        assert incident["saw"] == "not answering for 18 min"
        assert incident["trigger"] == "first restart did not help in 5 min: port open, no answer"
        assert incident["cause"] == "Cause unknown: process alive, no answer"
        assert [seen["process"]["state"] for seen in incident["evidence"].values()] == ["alive", "alive"]
        assert incident["evidence"]["before the forced restart"]["process"]["pid"] == wedged
        assert len(world.alerts) == 1 and world.alerts[0].startswith("Came back in")
        assert not app.escalation.due() and app.escalation.recovered() is True
        world.prevent_lock_runs_again()
    finally:
        bystander.kill()
        bystander.wait(10)

    sources = diagnostics_bundle.Sources(
        log_dir=world.logs, inbox_dir=tmp_path / "inbox", managed_file=tmp_path / "m.json",
        sessions_file=tmp_path / "s.json", webapp_port=1, session_host_port=2, tray_pid_file=tmp_path / ".pid")
    saved = diagnostics_bundle.save_bundle(sources, 15, out_dir=tmp_path / "out", now=datetime.now())
    logged = saved.path.read_text(encoding="utf-8").split("== Logs, oldest first")[1]
    assert "FORCE-RESTART webapp starting (trigger: first restart did not help in 5 min: port open, no answer" in logged
    assert f"FORCE-RESTART webapp stopped pid {wedged}, started pid {incident['started_pid']}, came back in" in logged


class _GoneHandle:
    """A child that ends at the first stop step while every call on its handle raises WinError 6."""

    def __init__(self, child: subprocess.Popen) -> None:
        self._child = child
        self.pid = child.pid

    def _end(self, *_a, **_kw):
        self._child.kill()
        self._child.wait(10)
        self._invalid()

    def _invalid(self, *_a, **_kw):
        raise OSError(9, "The handle is invalid", None, 6)

    send_signal = terminate = kill = _end
    poll = wait = _invalid


def test_a_stop_on_an_invalid_handle_still_starts_the_replacement(make_tray):
    world = make_tray([_WEDGED, _SERVING])
    manager = world.app.manager
    manager._proc = manager._spawned = _GoneHandle(manager._proc)
    world.app._heal_webapp(DUE)
    world.prevent_lock_runs_again()
    assert heal_incidents.read() == [] and world.alerts == []


def test_a_stop_that_raises_still_starts_the_replacement(make_tray, monkeypatch):
    world = make_tray([_WEDGED, _SERVING])

    def _boom(**_kw):
        raise SystemError("returned a result with an exception set")

    monkeypatch.setattr(world.app.manager, "stop", _boom)
    monkeypatch.setattr(tray, "_reclaim_port", lambda _p: world.app.manager.kill_child() and None)
    world.app._heal_webapp(DUE)
    world.prevent_lock_runs_again()
    assert heal_incidents.read() == []


def test_a_restart_that_raises_is_followed_by_the_forced_one_at_once(make_tray, monkeypatch):
    world = make_tray([_WEDGED, _SERVING])
    start, failures = world.app.manager.start, [SystemError("returned a result with an exception set")]

    def _start(**kw):
        if failures:
            raise failures.pop()
        return start(**kw)

    monkeypatch.setattr(world.app.manager, "start", _start)
    world.app._heal_webapp(DUE)
    [incident] = heal_incidents.read()
    assert incident["came_back"] is True
    assert incident["trigger"] == "restart failed"
    assert incident["error"] == "SystemError: returned a result with an exception set"
    assert len(world.alerts) == 1


def test_a_normal_heal_brings_prevent_lock_back_with_no_forced_restart(make_tray):
    world = make_tray([_WEDGED, _SERVING])
    world.app._heal_webapp(DUE)
    world.prevent_lock_runs_again()
    assert heal_incidents.read() == [] and world.alerts == []


def _escalation(force: Callable[[], ForcedRestart], world: Dict[str, float], lines: List[str], tmp_path, monkeypatch,
                evidence: Iterable[Dict] = ()):
    monkeypatch.setattr(heal_incidents, "INCIDENTS_FILE", tmp_path / "heal-incidents.json")
    monkeypatch.setattr(webapp_stderr, "LOG_PATH", tmp_path / "webapp-stderr.log")

    def clock() -> float:
        return world["now"]

    budget = RestartBudget(max_per_hour=1, clock=clock)
    looks = iter(evidence)
    return budget, Escalation(force, budget, lines.append, lambda _k, _t, body: lines.append(f"ALERT {body}"),
                              lambda _since, _busy: next(looks), clock)


def test_the_hourly_cap_holds_a_forced_restart_back_and_a_failed_one_is_alerted(tmp_path, monkeypatch):
    world, lines = {"now": 0.0}, []

    def _force() -> ForcedRestart:
        raise RuntimeError("bound but did not answer")

    budget, escalation = _escalation(_force, world, lines, tmp_path, monkeypatch)
    budget.record()
    escalation.restarted(OSError("no"))
    assert escalation.run(HEALTH_BOUND_NOT_ANSWERING, 60) is False
    assert escalation.run(HEALTH_BOUND_NOT_ANSWERING, 60) is False
    assert len(lines) == 1 and "deferred (restart failed): hourly cap reached" in lines[0]

    world["now"] = 3600.0
    assert escalation.due() and escalation.run(HEALTH_BOUND_NOT_ANSWERING, 60) is True
    assert not escalation.due()
    assert [line for line in lines if line.startswith("ALERT")] == [
        "ALERT Failed: RuntimeError: bound but did not answer. Cause unknown: process and port not readable (not answering for 60s; restart failed)"]
    assert escalation.recovered() is False
    assert heal_incidents.read()[0]["outcome"].startswith("Answering again at ")


def test_the_record_keeps_the_first_settled_cause_and_names_what_still_fails(tmp_path, monkeypatch):
    refused = {"process": {"state": "alive"}, "port": "refused"}
    looks = [{**refused, "stall": "slow.py:9 read_all"}, refused, {**refused, "network": {"state": "down"}}]
    world, lines = {"now": 0.0}, []
    _budget, escalation = _escalation(lambda: ForcedRestart(1, 2, False, 120), world, lines, tmp_path, monkeypatch, looks)
    escalation.failing(780)
    escalation.before_restart()
    escalation.restarted(None)
    world["now"] = ESCALATE_AFTER_S
    assert escalation.run(HEALTH_BOUND_NOT_ANSWERING, 1080) is True
    [row] = heal_incidents.read()
    assert row["evidence"] == dict(zip(
        ("before the restart", "before the forced restart", "after the forced restart"), looks))
    page = heal_incidents.page_row(row)
    assert page["cause"] == "Process alive, stuck in slow.py:9 read_all"
    assert page["outcome"] == "No answer after 2 min"
    assert page["reason"] == "not answering for 18 min · still failing: port refused, network down"
    escalation.recovered()
    page = heal_incidents.page_row(heal_incidents.read()[0])
    assert page["reason"] == "not answering for 18 min · first restart did not help in 5 min: port refused"


@pytest.mark.parametrize("blocked", [True, False])
def test_the_stall_frame_is_the_main_threads_innermost_one(tmp_path, monkeypatch, blocked):
    monkeypatch.setattr(webapp_stderr, "LOG_PATH", tmp_path / "webapp-stderr.log")
    assert heal_incidents.last_stall_frame() is None
    stacks = ('Thread 0x01 (most recent call first):\n  File "C:\\x\\pool.py", line 5 in wait\n\n'
              'Current thread 0x02 (most recent call first):\n  File "C:\\x\\slow.py", line 9 in read_all\n'
              '  File "C:\\x\\main.py", line 1 in <module>\n')
    line = "2026-03-04 10:00:00 [ERROR] "
    text = (f"{line}event loop blocked for 20s; every thread's stack follows\n{stacks}" if blocked
            else f"{stacks}{line}no Python code ran for 31s: native code held the interpreter\n")
    webapp_stderr.previous_path(webapp_stderr.LOG_PATH).write_text(text, encoding="utf-8")
    assert heal_incidents.last_stall_frame() == "slow.py:9 read_all (dump 03-04 10:00)"
    assert heal_incidents.stall_frame_since(datetime(2026, 3, 4, 9, 50)) == "slow.py:9 read_all"
    assert heal_incidents.stall_frame_since(datetime(2026, 3, 4, 10, 1)) is None
