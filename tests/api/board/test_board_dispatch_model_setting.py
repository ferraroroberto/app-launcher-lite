"""The Board's saved "Start with" model: ``board_dispatch_model`` is empty until
a pick is saved, saves ``copilot:<id>`` for a listed model id, refuses anything
else, and falls back to empty on load once the model list drops the pick."""

from __future__ import annotations

import json

KEY = "board_dispatch_model"


def test_a_listed_pick_saves_and_anything_else_is_refused(webapp_client):
    from src.webapp_config import load_webapp_config

    client, app, overrides = webapp_client
    body = client.get("/api/config").json()
    assert body[KEY] == ""
    model = body["copilot"]["models_available"][0]
    pick = f"copilot:{model}"
    assert client.post("/api/config", json={KEY: pick}).status_code == 200
    assert client.get("/api/config").json()[KEY] == pick
    assert load_webapp_config(overrides["tmp_webapp_cfg_path"]).board_dispatch_model == pick
    for bad in (model, "copilot:no-such-model", "copilot:", "copilot:default", None, 0):
        assert client.post("/api/config", json={KEY: bad}).status_code == 400, bad
    assert getattr(app.state.webapp_config, KEY) == pick
    assert client.post("/api/config", json={KEY: ""}).status_code == 200
    assert client.get("/api/config").json()[KEY] == ""


def test_a_pick_saved_with_its_model_list_is_checked_against_that_list(webapp_client):
    client, _app, _overrides = webapp_client
    patch = {"copilot_models": ["only-model"], KEY: "copilot:only-model"}
    assert client.post("/api/config", json=patch).status_code == 200
    assert client.get("/api/config").json()[KEY] == "copilot:only-model"


def test_a_pick_the_model_list_no_longer_offers_loads_as_empty(tmp_path):
    from src.webapp_config import load_webapp_config

    path = tmp_path / "webapp_config.json"
    path.write_text(json.dumps({"copilot_models": ["kept"], KEY: "copilot:dropped"}), encoding="utf-8")
    assert load_webapp_config(path, apply_env_override=False).board_dispatch_model == ""
