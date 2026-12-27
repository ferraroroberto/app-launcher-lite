"""Every webapp start first brings the packages in line with requirements.txt."""

from __future__ import annotations

import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import List

import pytest

from app.tray import tray
from app.webapp import manager as manager_mod
from app.webapp.manager import WebappManager, WebappManagerConfig
from src import self_update
from src.launching import requirements_sync as rs
from src.monitoring import webapp_stderr

PIN = "zz-helper @ file:./assets/wheels/zz_helper-1.1.0-py3-none-any.whl"


def _installed(site: Path, name: str, version: str) -> None:
    for old in site.glob(f"{name}-*.dist-info"):
        old.rename(site / f"{old.name}.gone")
    info = site / f"{name}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "ROOT", tmp_path)
    monkeypatch.setattr(rs, "MEMO_FILE", tmp_path / "webapp" / "requirements-sync.json")
    monkeypatch.setattr(self_update, "owns_environment", lambda _root: True)
    site = tmp_path / "site"
    _installed(site, "zz_plain", "2.4")
    _installed(site, "zz_helper", "1.0.1")
    monkeypatch.syspath_prepend(str(site))
    (tmp_path / "requirements.txt").write_text(f"# deps\nzz-plain>=2.0  # why\n{PIN}\n", encoding="utf-8")
    return tmp_path


def test_a_shared_environment_is_left_alone(root, monkeypatch):
    monkeypatch.setattr(self_update, "owns_environment", lambda _root: False)
    result = rs.sync(install=lambda *_a: pytest.fail("installed into another checkout's environment"))
    assert result.state == rs.SKIPPED and result.detail


def test_one_failing_line_neither_blocks_the_others_nor_outlives_the_budget(root):
    (root / "requirements.txt").write_text("zz-a\nzz-b\nzz-c\n", encoding="utf-8")
    now = [0.0]
    asked: List[str] = []

    def install(args, _left):
        asked.append(args[0])
        now[0] += rs.INSTALL_BUDGET_S / 2
        return "ERROR: no such package" if args[0] == "zz-a" else None

    result = rs.sync(install=install, clock=lambda: now[0])
    assert asked == ["zz-a", "zz-b"]
    assert result.state == rs.FAILED
    assert "zz-a: ERROR: no such package" in result.detail and "zz-c: no time left" in result.detail


@pytest.mark.parametrize("works", [True, False])
def test_helpers_too_old_to_check_are_replaced_first(root, monkeypatch, works):
    monkeypatch.setattr(sys, "prefix", str(root / ".venv"))
    monkeypatch.setitem(sys.modules, "src.self_update", SimpleNamespace())  # has no sync_requirements
    (root / "requirements.txt").write_text("fleet-helpers @ file:./new.whl\n", encoding="utf-8")
    asked: List[list] = []

    def install(args, _left):
        asked.append(list(args))
        return None if works else "ERROR: no route"

    result = rs.sync(install=install)
    assert asked[0] == ["--no-deps", "fleet-helpers @ file:./new.whl"]
    if works:
        assert hasattr(sys.modules["src.self_update"], "sync_requirements")
    else:
        assert result.state == rs.FAILED and "no route" in result.detail


class _Restart:
    """A tray whose manager records the order of installs and spawns, on fake packages."""

    def __init__(self, monkeypatch, root, *, works: bool) -> None:
        self.events: List[str] = []
        self.alerts: List[str] = []
        self.now = 1000.0

        def install(args, _left: float):
            self.events.append(f"install {args[0]}")
            if not works:
                return "ERROR: no route to the index"
            _installed(root / "site", "zz_helper", "1.1.0")
            return None

        monkeypatch.setattr(rs, "sync", partial(rs.sync, install=install, clock=lambda: self.now))
        monkeypatch.setattr(tray, "WATCHDOG_LOG", root / "webapp" / "watchdog.log")
        monkeypatch.setattr(tray, "_alert", lambda _key, _title, body: self.alerts.append(body))
        monkeypatch.setattr(webapp_stderr, "LOG_PATH", root / "webapp" / "webapp-stderr.log")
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
    log = (root / "webapp" / "watchdog.log").read_text(encoding="utf-8")
    assert "PACKAGES packages installed: zz-helper 1.0.1 → 1.1.0" in log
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


def test_this_repos_own_requirements_can_all_be_compared():
    self_update.packages_to_install((Path(tray.__file__).parents[2] / "requirements.txt").read_text(encoding="utf-8"))
