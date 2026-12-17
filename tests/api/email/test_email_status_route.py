"""``GET /api/email/status`` and the Settings > Email switch, with folder-explorer faked."""

from __future__ import annotations

from typing import Any

import pytest

from src import app_config
from src.clients import folder_explorer
from src.webapp_config import WebappConfig
from tests.unit.clients.test_folder_explorer import FakeExplorer, ok_status


@pytest.fixture
def explorer(monkeypatch: pytest.MonkeyPatch):
    fake = FakeExplorer()
    monkeypatch.setattr(app_config, "resolve_folder_explorer_port", lambda *_a: fake.port)
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def _switch(client: Any, on: bool) -> None:
    assert client.post("/api/config", json={"email_enabled": on}).status_code == 200


def test_the_switch_is_off_by_default_and_round_trips(webapp_client) -> None:
    client, app, _ = webapp_client
    assert WebappConfig().email_enabled is False
    assert client.get("/api/config").json()["email"] == {"enabled": False}
    _switch(client, True)
    assert app.state.webapp_config.email_enabled is True
    assert client.get("/api/config").json()["email"] == {"enabled": True}


@pytest.mark.parametrize("value", ["true", 1, None, "false"])
def test_a_non_boolean_never_flips_it(webapp_client, value: Any) -> None:
    client, app, _ = webapp_client
    assert client.post("/api/config", json={"email_enabled": value}).status_code == 400
    assert app.state.webapp_config.email_enabled is False


def test_off_answers_enabled_false_without_probing(webapp_client, explorer: FakeExplorer) -> None:
    client, _app, _ = webapp_client
    assert client.get("/api/email/status").json() == {
        "enabled": False, "state": "off", "reason": None, "base_url": None}
    assert explorer.requests == []


def test_available(webapp_client, explorer: FakeExplorer) -> None:
    client, _app, _ = webapp_client
    _switch(client, True)
    assert client.get("/api/email/status").json() == {
        "enabled": True, "state": "available", "reason": None, "base_url": explorer.url}


def test_email_not_set_up_there(webapp_client, explorer: FakeExplorer) -> None:
    client, _app, _ = webapp_client
    _switch(client, True)
    explorer.body = ok_status("not-configured", "no email folders are set")
    got = client.get("/api/email/status").json()
    assert (got["enabled"], got["state"], got["reason"]) == (True, "not-set-up", "no email folders are set")


def test_folder_explorer_not_answering_and_the_launcher_carries_on(
        webapp_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _app, _ = webapp_client
    _switch(client, True)
    monkeypatch.setattr(folder_explorer, "_TIMEOUT", 0.3)
    monkeypatch.setattr(app_config, "resolve_folder_explorer_port", lambda *_a: 1)
    got = client.get("/api/email/status").json()
    assert (got["enabled"], got["state"]) == (True, "not-answering")
    assert client.get("/api/config").status_code == 200  # the rest of the launcher is unaffected
