"""What Settings offers for the second git host: glab's sign-in state and the checkout to suggest."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.clients import glab_cli
from src.package_sync import release_setup, release_target
from src.webapp_config import WebappConfig
from tests._git_helper import git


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


def _checkout(root: Path, *remotes: str) -> Path:
    git(root.parent, "init", "-q", str(root))
    for name in remotes:
        git(root, "remote", "add", name, str(root.parent / f"{name}.git"))
    (root / release_target.PUBLISHER).parent.mkdir(parents=True)
    (root / release_target.PUBLISHER).write_text("", encoding="utf-8")
    return root


def test_the_checkout_and_second_remote_are_detected_only_when_one_fits(tmp_path):
    cfg = WebappConfig(projects_dir=str(tmp_path))
    nothing = release_target.detect(cfg)
    assert (nothing.checkout, nothing.second) == ("", "")
    assert nothing.why == "no project folder on this computer holds the release publisher"

    first = _checkout(tmp_path / "source", "origin", "copy")
    found = release_target.detect(cfg)
    assert (found.checkout, found.source, found.second, found.why) == (str(first.resolve()), "origin", "copy", "")
    assert found.checkout_detected and found.second_detected

    git(first, "remote", "add", "fork", str(tmp_path / "fork.git"))
    several = release_target.detect(cfg)
    assert (several.second, several.why) == ("", "the checkout has 2 remotes besides origin, so none is picked")
    assert release_target.detect(WebappConfig(projects_dir=str(tmp_path), release_second_remote="fork")).second == "fork"

    _checkout(tmp_path / "source-two", "origin")
    assert release_target.detect(cfg).why == (
        "2 folders on this computer hold the release publisher, so none is picked")
