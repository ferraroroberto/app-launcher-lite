"""Every headless Copilot run names a model: ``src.launching.headless_model`` and its app-side caller."""

from __future__ import annotations

import json
import subprocess

import pytest

from src.clients import copilot_vision
from src.launching.headless_model import headless_model
from src.webapp_settings.values import DEFAULT_COPILOT_MODEL, WEBAPP_CONFIG_PATH_ENV


@pytest.fixture
def saved_config(tmp_path, monkeypatch):
    """Point the resolver at a temp ``webapp_config.json``; call it to write one."""
    target = tmp_path / "webapp_config.json"
    monkeypatch.setenv(WEBAPP_CONFIG_PATH_ENV, str(target))
    return lambda body: target.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")


@pytest.mark.parametrize(("saved", "requested", "expected"), [
    (None, "", DEFAULT_COPILOT_MODEL),
    ({"copilot_model": "gpt-6-luna"}, "", "gpt-6-luna"),
    ({"copilot_model": "gpt-6-luna"}, "default", "gpt-6-luna"),
    ({"copilot_model": "gpt-6-luna"}, "asked-for", "asked-for"),
    ({"copilot_model": "own-id", "copilot_models": ["own-id"]}, "", "own-id"),
    ({"copilot_model": ""}, "", DEFAULT_COPILOT_MODEL),
    ({"copilot_model": "default"}, "", DEFAULT_COPILOT_MODEL),
    # A saved id the list no longer offers is unset, as the app's own loader reads it.
    ({"copilot_model": "gone-id", "copilot_models": ["own-id"]}, "", DEFAULT_COPILOT_MODEL),
    ("{half", "", DEFAULT_COPILOT_MODEL),
])
def test_the_model_is_the_asked_one_else_the_saved_one_else_the_default(saved_config, saved, requested, expected):
    if saved is not None:
        saved_config(saved)
    assert headless_model(requested) == expected


@pytest.mark.parametrize("requested", ["", "default"])
def test_a_screenshot_run_with_no_model_still_passes_one(saved_config, monkeypatch, requested):
    saved_config({"copilot_model": "gpt-6-luna"})
    argvs: list = []

    def fake_run(argv, **_kwargs):
        argvs.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    monkeypatch.setattr(copilot_vision, "copilot_exe", lambda: "copilot")
    monkeypatch.setattr(copilot_vision.subprocess, "run", fake_run)
    assert copilot_vision.ask_with_images("look", [], model=requested, timeout=5) == "ok"
    assert argvs[0][argvs[0].index("--model") + 1] == "gpt-6-luna"
