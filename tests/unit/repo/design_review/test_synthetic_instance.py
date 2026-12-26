"""The design-review synthetic instance is declared and isolated from the live install."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from app.webapp.routers import misc
from scripts import design_review_synthetic as synthetic
from src import system_load
from src.monitoring import launcher_health
from src.agents import agent_of
from tests.e2e import _invented_machine
from tests.host._synthetic_host import SYNTHETIC_ACCOUNT

REPO_ROOT = Path(__file__).resolve().parents[4]


def _seed(tmp_path: Path) -> synthetic.Paths:
    (tmp_path / "app" / "config").mkdir(parents=True)
    return synthetic.seed(tmp_path, tmp_path / "app", session_host_port=45001, webapp_port=45002)


def test_fleet_toml_declares_a_launcher_that_exists() -> None:
    block = tomllib.loads((REPO_ROOT / ".fleet.toml").read_text(encoding="utf-8"))["design"]["review"]["synthetic"]
    assert (REPO_ROOT / block["command"][0]).is_file()
    # The drawer's Chat and Terminal buttons must open on the stub session, so they are not vetoed.
    assert not {".board-open-chat", ".board-open-terminal"} & set(block["no_go"])


def test_seeded_config_points_every_path_into_the_temp_tree(tmp_path: Path) -> None:
    paths = _seed(tmp_path)
    config = json.loads(paths.webapp_config.read_text(encoding="utf-8"))
    for key in ("projects_dir", "apps_scan_root", "team_os_dir", "sessions_state_file", "chief_plan_file",
                "chief_managed_file", "chief_inbox_dir", "fleet_config_dir"):
        assert Path(config[key]).is_relative_to(tmp_path), key
    assert config["session_host_port"] == 45001 and config["port"] == 45002
    jobs = json.loads((paths.app / "config" / "jobs.json").read_text(encoding="utf-8"))["jobs"]
    assert [job["id"] for job in jobs] == ["synthetic-weekly-report"]


def test_env_redirects_the_home_and_the_forge_and_the_board_row_names_the_session(tmp_path: Path) -> None:
    paths = _seed(tmp_path)
    env = synthetic.isolated_env(paths, 45001)
    assert SYNTHETIC_ACCOUNT in env["HOME"] and Path(env["HOME"]).is_relative_to(tmp_path)
    assert json.loads(env["LAUNCHER_GLAB_CMD"])[-1].endswith("_synthetic_glab.py")
    row = synthetic.state_rows(paths, "sid-1")[synthetic.STATE_KEY]
    assert row["launcher_session_id"] == "sid-1" and agent_of(row) == "copilot"


def test_the_instance_reads_an_invented_pc(monkeypatch: pytest.MonkeyPatch) -> None:
    _invented_machine.install(monkeypatch.setattr)
    assert [(o.port, o.pid) for o in misc.list_app_listeners()] == [(8601, 4101), (8602, 4102)]
    assert system_load.read() == system_load.read()
    assert system_load.read()["cpu_percent"] == 12.0
    assert launcher_health.restart_fact(None) == {"state": "none"}  # type: ignore[arg-type]
