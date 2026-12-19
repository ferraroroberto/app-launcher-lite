"""The Team OS root is not a broad-config field: its own route sets it, behind the PC-or-tailnet gate.

``POST /api/config`` refuses the key; ``POST /api/settings/team-os-root`` accepts
only a folder inside an approved root, from the PC itself or over Tailscale.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from src.team_os import root as team_os_root
from tests._auth import AUTH_HEADER

ROUTE = "/api/settings/team-os-root"
_PC = ("127.0.0.1", 50000)
_LAN = ("192.168.1.50", 50000)


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch) -> Path:
    """An approved root holding one folder, pinned so no machine's real fleet decides the result."""
    approved = (tmp_path / "fleet").resolve()
    (approved / "team-os").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    monkeypatch.setattr(team_os_root, "approved_roots", lambda: [approved])
    return approved


@pytest.fixture
def pc(webapp_client):
    """``(client, app, saved)``: the PC itself, and a reader of ``team_os_dir`` in the saved file."""
    _client, app, overrides = webapp_client

    def saved():
        return json.loads(overrides["tmp_webapp_cfg_path"].read_text()).get("team_os_dir")

    return TestClient(app, client=_PC, headers=AUTH_HEADER), app, saved


def test_a_broad_config_update_cannot_repoint_the_root(pc, fleet) -> None:
    client, app, saved = pc
    before, on_disk = app.state.webapp_config.team_os_dir, saved()
    resp = client.post("/api/config", json={"team_os_dir": str(fleet / "team-os"), "copilot_effort": "low"})
    assert resp.status_code == 400
    assert "team-os-root" in resp.json()["detail"]
    assert app.state.webapp_config.team_os_dir == before
    # The refusal comes before any write, so the other key in the body did not land either.
    assert app.state.webapp_config.copilot_effort != "low"
    assert saved() == on_disk


def test_the_dedicated_route_saves_a_folder_inside_an_approved_root(pc, fleet) -> None:
    client, app, saved = pc
    target = fleet / "team-os"
    resp = client.post(ROUTE, json={"team_os_dir": f'  "{target}"  '})
    assert resp.status_code == 200, resp.text
    assert resp.json()["team_os_dir"] == str(target)
    assert app.state.webapp_config.team_os_dir == str(target)
    assert saved() == str(target)


@pytest.mark.parametrize("make", [
    pytest.param(lambda fleet: fleet.parent, id="the-parent-of-the-approved-root"),
    pytest.param(lambda fleet: fleet, id="the-approved-root-itself"),
    pytest.param(lambda fleet: fleet / "team-os" / ".." / ".." / "outside", id="dotdot-out"),
    pytest.param(lambda fleet: fleet / "missing", id="a-missing-folder"),
])
def test_a_folder_outside_the_approved_roots_is_refused(pc, fleet, make) -> None:
    client, app, saved = pc
    before, on_disk = app.state.webapp_config.team_os_dir, saved()
    resp = client.post(ROUTE, json={"team_os_dir": str(make(fleet))})
    assert resp.status_code == 400
    assert app.state.webapp_config.team_os_dir == before
    assert saved() == on_disk


@pytest.mark.parametrize("value", [None, "", "   ", 5, ["x"], "relative/team-os", r"\\server\share\team-os"])
def test_a_value_that_is_no_absolute_local_folder_is_refused(pc, fleet, value) -> None:
    client, app, _ = pc
    before = app.state.webapp_config.team_os_dir
    assert client.post(ROUTE, json={"team_os_dir": value}).status_code == 400
    assert app.state.webapp_config.team_os_dir == before


def test_a_file_is_refused(pc, fleet) -> None:
    client, _, _ = pc
    target = fleet / "notes.txt"
    target.write_text("x")
    resp = client.post(ROUTE, json={"team_os_dir": str(target)})
    assert resp.status_code == 400
    assert "file" in resp.json()["detail"]


def test_a_link_out_of_the_approved_root_is_judged_by_where_it_leads(pc, fleet) -> None:
    client, app, _ = pc
    link = fleet / "escape"
    try:
        link.symlink_to(fleet.parent / "outside", target_is_directory=True)
    except OSError:
        pytest.skip("this account may not create symlinks")
    before = app.state.webapp_config.team_os_dir
    assert client.post(ROUTE, json={"team_os_dir": str(link)}).status_code == 400
    assert app.state.webapp_config.team_os_dir == before


def test_the_public_tunnel_cannot_repoint_the_root(pc, fleet) -> None:
    _client, app, saved = pc
    before, on_disk = app.state.webapp_config.team_os_dir, saved()
    tunnel = TestClient(app, client=_LAN, headers=AUTH_HEADER)
    resp = tunnel.post(ROUTE, json={"team_os_dir": str(fleet / "team-os")}, headers={"Cf-Ray": "1"})
    assert resp.status_code == 403
    assert "the Team OS folder can only be changed" in resp.json()["detail"]
    assert app.state.webapp_config.team_os_dir == before
    assert saved() == on_disk


def test_a_private_lan_peer_cannot_repoint_the_root_even_with_the_lan_switch_on(pc, fleet) -> None:
    _client, app, saved = pc
    app.state.webapp_config.terminal_allow_private_lan = True
    before, on_disk = app.state.webapp_config.team_os_dir, saved()
    lan = TestClient(app, client=_LAN, headers=AUTH_HEADER)
    assert lan.post(ROUTE, json={"team_os_dir": str(fleet / "team-os")}).status_code == 403
    assert app.state.webapp_config.team_os_dir == before
    assert saved() == on_disk


def test_the_approved_roots_are_not_a_setting(pc) -> None:
    """Nothing in the saved config can widen the list the folder is checked against."""
    _client, app, _ = pc
    drive = Path(team_os_root.PROJECT_ROOT.anchor)
    app.state.webapp_config.projects_dir = str(drive)
    app.state.webapp_config.team_os_dir = str(drive)
    assert drive.resolve() not in team_os_root.approved_roots()


def test_a_root_named_in_the_process_environment_is_approved(pc, tmp_path, monkeypatch) -> None:
    """An install whose checkout sits elsewhere names it when it starts the app; a request cannot."""
    client, app, _ = pc
    elsewhere = (tmp_path / "elsewhere").resolve()
    (elsewhere / "team-os").mkdir(parents=True)
    assert client.post(ROUTE, json={"team_os_dir": str(elsewhere / "team-os")}).status_code == 400
    monkeypatch.setenv(team_os_root.APPROVED_ROOTS_ENV, str(elsewhere))
    resp = client.post(ROUTE, json={"team_os_dir": str(elsewhere / "team-os")})
    assert resp.status_code == 200, resp.text
    assert app.state.webapp_config.team_os_dir == str(elsewhere / "team-os")
