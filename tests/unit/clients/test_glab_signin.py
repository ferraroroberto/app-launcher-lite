"""Which sign-in each ``glab`` call gets, where it runs, and that no token leaks.

``glab`` is faked at the ``subprocess.run`` seam; every host and token is invented.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.board.owner import owner_checks
from src.clients import gitlab, glab_cli, glab_signin
from tests._fake_glab import NOT_SIGNED_IN, TOKEN, FakeGlab

HOST = "gitlab.example.test"


def _use(monkeypatch, location: str = "", host: str = HOST) -> None:
    monkeypatch.setattr(glab_signin, "settings", lambda: (location, host))


def _env_file(monkeypatch, tmp_path: Path, text: str) -> None:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(glab_signin, "ENV_FILE", path)


def _own_sign_in(works: bool):
    def answer(args):
        if args[:2] == ["auth", "status"]:
            return (0, "ok", "") if works else (1, "", NOT_SIGNED_IN)
        return 0, "[]", ""

    return answer


def test_the_env_file_token_reaches_every_board_read_when_glab_has_none(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    _use(monkeypatch)
    _env_file(monkeypatch, tmp_path, f'# comment\nexport GITLAB_TOKEN="{TOKEN}"\n')
    fake = FakeGlab(monkeypatch, _own_sign_in(False))
    snap = gitlab.refresh("grp", HOST)
    assert snap["error"] is None and TOKEN not in str(snap) + caplog.text
    reads = [c for c in fake.calls if c["args"][0] == "api"]
    assert len(reads) > 3
    for call in reads:
        assert call["env"]["GITLAB_TOKEN"] == TOKEN and call["env"]["GITLAB_HOST"] == HOST
        assert Path(call["cwd"]).name == "app-launcher-lite-glab"
        assert TOKEN not in " ".join(call["args"])
    # glab is asked about its own sign-in once, then the answer is reused.
    assert [c["args"][:2] for c in fake.calls].count(["auth", "status"]) == 1


def test_glabs_own_sign_in_outranks_the_env_file(monkeypatch, tmp_path):
    _use(monkeypatch)
    _env_file(monkeypatch, tmp_path, f"GITLAB_TOKEN={TOKEN}\n")
    fake = FakeGlab(monkeypatch, _own_sign_in(True))
    glab_cli.run(["api", "user"], host=HOST, timeout=5)
    assert "GITLAB_TOKEN" not in fake.calls[-1]["env"]


def test_a_config_folder_or_its_config_yml_is_passed_as_glab_config_dir(monkeypatch, tmp_path):
    folder = tmp_path / "glab-cli"
    folder.mkdir()
    (folder / "config.yml").write_text("hosts: {}\n", encoding="utf-8")
    fake = FakeGlab(monkeypatch)
    monkeypatch.setenv("GITLAB_TOKEN", "inherited-value")
    for location in (str(folder), f'"{folder / "config.yml"}"'):
        _use(monkeypatch, location)
        glab_cli.run(["api", "user"], host=HOST, timeout=5)
        env = fake.calls[-1]["env"]
        assert env["GLAB_CONFIG_DIR"] == str(folder)
        # An inherited token would outrank the folder the owner chose.
        assert "GITLAB_TOKEN" not in env


def test_a_token_file_travels_to_the_configured_host_only(monkeypatch, tmp_path):
    token_file = tmp_path / "token.txt"
    token_file.write_text(f"﻿{TOKEN}\r\n", encoding="utf-8")
    _use(monkeypatch, str(token_file))
    fake = FakeGlab(monkeypatch)
    glab_cli.run(["api", "user"], timeout=5)
    assert fake.calls[-1]["env"]["GITLAB_TOKEN"] == TOKEN
    assert fake.calls[-1]["env"]["GITLAB_HOST"] == HOST
    glab_cli.run(["api", "user"], host="gitlab.elsewhere.test", timeout=5)
    assert "GITLAB_TOKEN" not in fake.calls[-1]["env"]


@pytest.mark.parametrize(("name", "content", "problem"), [
    ("absent.txt", None, glab_signin.PROBLEM_MISSING),
    ("empty.txt", "\n", glab_signin.PROBLEM_UNUSABLE),
    ("two.env", f"GITLAB_TOKEN={TOKEN}\n", glab_signin.PROBLEM_UNUSABLE),
    ("", "folder", glab_signin.PROBLEM_UNUSABLE),
])
def test_a_bad_location_is_its_own_problem_and_runs_no_glab(monkeypatch, tmp_path, name, content, problem):
    path = tmp_path / name if name else tmp_path / "no-config-here"
    if content == "folder":
        path.mkdir()
    elif content is not None:
        path.write_text(content, encoding="utf-8")
    _use(monkeypatch, str(path))
    fake = FakeGlab(monkeypatch)
    with pytest.raises(glab_cli.GlabError) as caught:
        glab_cli.run(["api", "user"], timeout=5)
    assert caught.value.kind == problem
    assert TOKEN not in str(caught.value)
    assert fake.calls == [] and not (tmp_path / "absent.txt").exists()


def test_a_failure_logs_the_command_and_message_without_the_token(monkeypatch, tmp_path, caplog):
    token_file = tmp_path / "token.txt"
    token_file.write_text(TOKEN, encoding="utf-8")
    _use(monkeypatch, str(token_file))
    FakeGlab(monkeypatch, lambda args: (1, "", f"saved a file\n   ERROR  \n  401 bad token {TOKEN}\n"))
    with caplog.at_level(logging.DEBUG), pytest.raises(glab_cli.GlabError) as caught:
        glab_cli.run(["mr", "create", "--title", "t"], timeout=5)
    assert str(caught.value) == "glab mr create exited 1: 401 bad token [redacted]"
    assert "glab mr create exited 1" in caplog.text and TOKEN not in caplog.text
    assert TOKEN not in repr(glab_cli.current_sign_in()[0])


def test_the_owner_check_helper_gets_the_same_token_held_to_its_host(monkeypatch, tmp_path):
    token_file = tmp_path / "token.txt"
    token_file.write_text(TOKEN, encoding="utf-8")
    _use(monkeypatch, str(token_file))
    FakeGlab(monkeypatch)
    env = owner_checks.cli_env()
    assert (env["GITLAB_TOKEN"], env[glab_signin.PINNED_HOST_ENV]) == (TOKEN, HOST)
    _use(monkeypatch)
    assert glab_signin.PINNED_HOST_ENV not in owner_checks.cli_env()
