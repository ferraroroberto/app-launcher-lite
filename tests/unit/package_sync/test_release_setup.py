"""What Settings offers for the second git host: glab's sign-in state and the checkout to suggest."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.clients import glab_cli
from src.package_sync import release_setup
from src.package_sync.second_host_publish import PUBLISHER
from src.webapp_config import WebappConfig


@pytest.mark.parametrize("answer, state", [
    ((0, "Logged in"), release_setup.LOGGED_IN),
    ((1, "x h has not been authenticated with glab; run `glab auth login`"), release_setup.NOT_LOGGED_IN),
    ((1, "x h: API call failed: GET https://h/api/v4/user: 401 {message: 401 Unauthorized}"),
     release_setup.NOT_LOGGED_IN),
    ((1, "x h: API call failed: dial tcp: no such host"), release_setup.UNKNOWN),
    (FileNotFoundError(), release_setup.NOT_INSTALLED),
    (subprocess.TimeoutExpired("glab", 1), release_setup.UNKNOWN),
])
def test_glabs_sign_in_is_logged_in_not_logged_in_or_unknown(monkeypatch, answer, state):
    def auth_status(host, env):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(glab_cli, "auth_status", auth_status)
    assert release_setup.glab_state("git.example.com") == state


def test_the_checkout_is_suggested_only_when_one_holds_the_publisher(tmp_path):
    def checkout(name: str) -> Path:
        root = tmp_path / name
        (root / ".git").mkdir(parents=True)
        (root / PUBLISHER).parent.mkdir(parents=True)
        (root / PUBLISHER).write_text("", encoding="utf-8")
        return root

    (tmp_path / "other" / ".git").mkdir(parents=True)
    cfg = WebappConfig(projects_dir=str(tmp_path))
    assert release_setup.suggest_checkout(cfg) == ""
    first = checkout("source")
    assert release_setup.suggest_checkout(cfg) == str(first.resolve())
    checkout("source-two")
    assert release_setup.suggest_checkout(cfg) == ""
