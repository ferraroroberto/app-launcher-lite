"""Settings > GitLab over the API: the saved token location and the connection test.

``glab`` is faked at the ``subprocess.run`` seam; every host and token is invented.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from src import webapp_config
from src.clients import glab_signin
from tests._fake_glab import NOT_SIGNED_IN, TOKEN, FakeGlab

# Captured at import, before the suite's autouse fixture stands in for it.
_SAVED_SETTINGS = glab_signin.settings


@pytest.fixture
def client(webapp_client, monkeypatch):
    monkeypatch.setattr(glab_signin, "settings", _SAVED_SETTINGS)
    client, _app, _paths = webapp_client
    saved = client.post("/api/config", json={"gitlab_host": "gitlab.example.test", "gitlab_group": "grp/sub"})
    assert saved.status_code == 200
    return client


def _test_with(client, monkeypatch, answer):
    fake = FakeGlab(monkeypatch, answer)
    return client.post("/api/gitlab/test").json(), fake


def test_the_token_location_saves_only_its_path_and_the_token_never_leaves(client, tmp_path, monkeypatch):
    token_file = tmp_path / "token.txt"
    token_file.write_text(TOKEN, encoding="utf-8")
    assert client.post("/api/config", json={"gitlab_token_location": f' "{token_file}" '}).status_code == 200
    assert client.get("/api/config").json()["gitlab_token_location"] == str(token_file)

    body, fake = _test_with(client, monkeypatch, lambda args: (0, json.dumps({"username": "someone"}), ""))
    assert (body["state"], body["user"]) == ("ok", "someone")
    assert body["source"] == glab_signin.SOURCE_WORDS[glab_signin.SOURCE_TOKEN_FILE]
    # Both calls are reads: the user, then the encoded group.
    assert [c["args"] for c in fake.calls] == [
        ["api", "user"], ["api", "groups/grp%2Fsub?with_projects=false"],
    ]
    assert all(c["env"]["GITLAB_TOKEN"] == TOKEN for c in fake.calls)
    for seen in (json.dumps(body), client.get("/api/config").text,
                 webapp_config.DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")):
        assert TOKEN not in seen


def _fails(stderr, status_text=""):
    def answer(args):
        if args[:2] == ["auth", "status"]:
            return 1, "", status_text
        return 1, "", stderr

    return answer


def _missing(args):
    raise FileNotFoundError("glab")


def _slow(args):
    raise subprocess.TimeoutExpired(["glab", *args], 20)


@pytest.mark.parametrize(("answer", "state"), [
    (_fails("glab: 401 Unauthorized (HTTP 401)", NOT_SIGNED_IN), "no_sign_in"),
    (_fails("glab: 401 Unauthorized (HTTP 401)", "x API call failed: 401"), "rejected"),
    (_fails('Get "https://gitlab.example.test/api/v4/user": dial tcp: lookup failed: no such host.'), "unreachable"),
    (_fails("glab: HTTP 404"), "unreachable"),
    (_slow, "unreachable"),
    (lambda args: (0, "<html>a web page</html>", ""), "unreachable"),
    (_missing, "no_glab"),
    (lambda args: (0, '{"username": "someone"}', "") if args[1] == "user" else (1, "", "404 Group Not Found"),
     "group_unreadable"),
    (_fails("something nobody has seen before"), "unknown"),
])
def test_each_way_the_connection_fails_is_its_own_state(client, monkeypatch, answer, state):
    body, _fake = _test_with(client, monkeypatch, answer)
    assert body["state"] == state and body["detail"]


def test_a_user_namespace_as_the_group_is_told_a_group_is_needed(client, monkeypatch):
    assert client.post("/api/config", json={"gitlab_group": "someone"}).status_code == 200

    def answer(args):
        if args[1] == "user":
            return 0, '{"username": "someone"}', ""
        if args[1].startswith("users?"):
            return 0, '[{"username": "someone"}]', ""
        return 1, "", "glab: 404 Group Not Found (HTTP 404)"

    body, _fake = _test_with(client, monkeypatch, answer)
    assert body["state"] == "group_unreadable"
    assert "personal (user) namespace" in body["detail"] and "needs a GitLab group" in body["detail"]


def test_a_missing_token_location_is_reported_and_asks_gitlab_nothing(client, tmp_path, monkeypatch):
    assert client.post("/api/config", json={"gitlab_token_location": str(tmp_path / "gone")}).status_code == 200
    body, fake = _test_with(client, monkeypatch, None)
    assert body["state"] == "location_missing" and fake.calls == []
