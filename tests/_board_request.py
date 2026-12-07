"""A stand-in request for driving ``board.get_board`` directly, off the HTTP stack."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace


def board_request(tmp_path: Path) -> SimpleNamespace:
    """The config fields the Board payload build reads, with its files under ``tmp_path``."""
    config = SimpleNamespace(
        sessions_state_file=str(tmp_path / "sessions-state.json"),
        session_host_port=8466,
        fleet_config_dir=str(tmp_path / "fleet-config"),
        projects_dir="",
        chief_plan_file=str(tmp_path / "chief-plan.json"),
        chief_managed_file=str(tmp_path / "chief-managed.json"),
        copilot_web_url_prefix="",
        gitlab_group="",
        gitlab_host="",
    )
    return SimpleNamespace(
        headers={}, app=SimpleNamespace(state=SimpleNamespace(webapp_config=config)))
