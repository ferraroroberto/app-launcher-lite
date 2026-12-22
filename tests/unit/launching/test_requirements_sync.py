"""Every webapp start first brings the packages in line with requirements.txt."""

from __future__ import annotations

from functools import partial
from types import SimpleNamespace
from typing import Dict, List

import pytest

from app.tray import tray
from app.webapp import manager as manager_mod
from app.webapp.manager import WebappManager, WebappManagerConfig
from src.launching import requirements_sync as rs
from src.monitoring import webapp_stderr

PIN = "helper @ file:./assets/wheels/helper-1.1.0-py3-none-any.whl"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "ROOT", tmp_path)
    monkeypatch.setattr(rs, "MEMO_FILE", tmp_path / "webapp" / "requirements-sync.json")
    monkeypatch.setattr(rs, "_foreign_environment", lambda: None)
    (tmp_path / "requirements.txt").write_text(f"# deps\nplain>=2.0  # why\n{PIN}\n", encoding="utf-8")
    return tmp_path


def test_only_missing_or_wrong_version_lines_are_unmet():
    text = "\n".join(["-r other.txt", "ok[extra]>=1.0", "old>=2.0", "gone", "elsewhere>=9; sys_platform == 'nowhere'",
                      PIN, "opaque @ https://example.invalid/archive.zip"])
    have = {"ok": "1.5", "old": "1.9", "helper": "1.0.1", "opaque": "3", "elsewhere": "1"}
    assert rs.unmet(text, have.get) == ["old>=2.0", "gone", PIN]
    assert rs.unmet(PIN, {"helper": "1.1.0"}.get) == []


def test_a_shared_environment_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "ROOT", tmp_path)
    result = rs.sync(install=lambda *_a: pytest.fail("installed into another checkout's environment"))
    assert result.state == rs.SKIPPED and result.detail


class _Restart:
    """A tray whose manager records the order of installs and spawns, on fake packages."""

    def __init__(self, monkeypatch, tmp_path, *, works: bool) -> None:
        self.events: List[str] = []
        self.alerts: List[str] = []
        self.have: Dict[str, str] = {"plain": "2.4", "helper": "1.0.1"}
        self.now = 1000.0

        def install(line: str, _left: float):
            self.events.append(f"install {line}")
            if not works:
                return "ERROR: no route to the index"
            self.have["helper"] = "1.1.0"
            return None

        monkeypatch.setattr(rs, "sync", partial(rs.sync, install=install, version_of=self.have.get,
                                                clock=lambda: self.now))
        monkeypatch.setattr(tray, "WATCHDOG_LOG", tmp_path / "webapp" / "watchdog.log")
        monkeypatch.setattr(tray, "_alert", lambda _key, _title, body: self.alerts.append(body))
        monkeypatch.setattr(webapp_stderr, "LOG_PATH", tmp_path / "webapp" / "webapp-stderr.log")
        monkeypatch.setattr(manager_mod, "check_tailscale_cert", lambda: None)
        monkeypatch.setattr(manager_mod.subprocess, "Popen", self._spawn)
        app = tray.TrayApp.__new__(tray.TrayApp)
        app._package_failure = None
        self.manager = WebappManager(WebappManagerConfig(host="127.0.0.1", port=1))
        monkeypatch.setattr(self.manager, "probe_health", lambda: manager_mod.HEALTH_DOWN)
        self.manager.before_spawn = app._check_packages

    def _spawn(self, *_a, **_k):
        self.events.append("spawn")
        return SimpleNamespace(pid=7, poll=lambda: None)

    def restart(self) -> None:
        self.manager._proc = None
        self.manager.start(wait=False)


def test_a_changed_pin_is_installed_before_the_webapp_starts(root, monkeypatch):
    world = _Restart(monkeypatch, root, works=True)
    world.restart()
    world.restart()
    assert world.events == [f"install {PIN}", "spawn", "spawn"]
    assert "PACKAGES packages installed: helper @" in (root / "webapp" / "watchdog.log").read_text(encoding="utf-8")
    assert world.alerts == []


def test_a_failing_install_is_recorded_alerted_once_and_the_webapp_still_starts(root, monkeypatch):
    world = _Restart(monkeypatch, root, works=False)
    world.restart()
    world.restart()  # minutes later: reported again, not installed again, not alerted again
    assert world.events == [f"install {PIN}", "spawn", "spawn"]
    log = (root / "webapp" / "watchdog.log").read_text(encoding="utf-8")
    assert log.count("PACKAGES package install failed") == 2 and "no route to the index" in log
    assert len(world.alerts) == 1
    world.now += rs.RETRY_AFTER_S
    world.restart()
    assert world.events[-2:] == [f"install {PIN}", "spawn"]
