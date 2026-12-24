"""/api/team-mirror: links saved to the config only, the list's states, publish, the gate.

The repos are tests/_team_mirror_repos.py's throwaway pair; every name is invented.
"""

from __future__ import annotations

import pytest

from src.middleware.routes import terminal_guard_level
from src.team_mirror import snapshot
from src.webapp_config import update_webapp_config
from tests._git_helper import GIT_HEAVY
from tests._pc_trust import treat_testclient_as_pc
from tests._team_mirror_repos import (
    TERM,
    commit_all,
    expected_files,
    files_at,
    make_world,
    write,
)

pytestmark = GIT_HEAVY


@pytest.fixture
def mirror_env(webapp_client, tmp_path, monkeypatch):

    # The client stands in for the PC itself so the terminal gate steps aside;
    # the gate has its own test below.
    treat_testclient_as_pc(monkeypatch)
    monkeypatch.setenv("APP_LAUNCHER_LITE_DATA_DIR", str(tmp_path / "data"))
    projects = tmp_path / "projects"
    world = make_world(tmp_path, monkeypatch, personal=projects / "shared-app")
    (projects / "other-app" / ".git").mkdir(parents=True)
    client, app, _ = webapp_client
    # Saved, not only set, because a link save reloads the config from its file.
    app.state.webapp_config = update_webapp_config(projects_dir=str(projects), team_mirrors=[])
    yield client, app, world


def _link(client, world, **over):
    body = {"team_url": str(world["team"]), "branch": "main", "leave_out": ["private", "local.cfg"], **over}
    return client.put("/api/team-mirror/links/shared-app", json=body)


def test_a_bad_link_is_refused_with_its_field(mirror_env):
    client, app, world = mirror_env
    resp = _link(client, world, branch="bad..name")
    assert resp.status_code == 400 and resp.json()["field"] == "branch"
    assert app.state.webapp_config.team_mirrors == []


def _rows(client):
    return {r["project"]: r for r in client.get("/api/team-mirror").json()["projects"]}


def test_linked_projects_come_first_and_each_block_is_a_to_z(mirror_env, tmp_path):
    client, _, world = mirror_env
    for name in ("Zulu", "bravo"):
        (tmp_path / "projects" / name / ".git").mkdir(parents=True)

    def order():
        return [r["project"] for r in client.get("/api/team-mirror").json()["projects"]]

    def link(name):
        return client.put(f"/api/team-mirror/links/{name}", json={"team_url": str(world["team"])})

    assert order() == ["bravo", "other-app", "shared-app", "Zulu"]
    assert link("Zulu").status_code == 200 and link("other-app").status_code == 200
    assert order() == ["other-app", "Zulu", "bravo", "shared-app"]
    assert client.delete("/api/team-mirror/links/other-app").status_code == 200
    assert order() == ["Zulu", "bravo", "other-app", "shared-app"]


def test_each_block_is_grouped_gitlab_then_github_then_the_rest(mirror_env, tmp_path):
    client, app, world = mirror_env
    app.state.webapp_config = update_webapp_config(gitlab_host="https://git.team-host.test")
    projects = tmp_path / "projects"
    origins = {
        "a-hub": "https://github.com/me/a.git",
        "b-lab": "git@gitlab.com:me/b.git",
        "c-own": "ssh://git@git.team-host.test:2222/me/c.git",
        "d-elsewhere": "https://forge.example.test/me/d.git",
        "e-hub": "git@github.com:me/e.git",
        "f-lab": "https://gitlab.com/me/f.git",
        "i-local": "/srv/mirrors/i.git",
    }
    for name, url in origins.items():
        write(projects / name, ".git/config", f'[remote "origin"]\n\turl = {url}\n'.encode())
    # A linked worktree reads its primary checkout's origin; a config that is no config reads as unknown.
    write(projects / "g-tree", ".git", b"gitdir: ../b-lab/.git/worktrees/g-tree\n")
    write(projects / "b-lab", ".git/worktrees/g-tree/commondir", b"../..\n")
    write(projects / "h-broken", ".git/config", b"not a git config\n")
    for name in ("a-hub", "d-elsewhere", "f-lab"):
        assert client.put(f"/api/team-mirror/links/{name}", json={"team_url": str(world["team"])}).status_code == 200

    rows = client.get("/api/team-mirror").json()["projects"]

    assert [(r["project"], r["source"], bool(r["link"])) for r in rows] == [
        ("f-lab", "gitlab", True), ("a-hub", "github", True), ("d-elsewhere", "other", True),
        ("b-lab", "gitlab", False), ("c-own", "gitlab", False), ("g-tree", "gitlab", False),
        ("e-hub", "github", False),
        # No origin (other-app, shared-app), an unreadable one (h-broken) and a local path share the last block.
        ("h-broken", "unknown", False), ("i-local", "other", False), ("other-app", "unknown", False),
        ("shared-app", "unknown", False),
    ]


def test_the_list_fetches_nothing_and_each_row_is_checked_on_its_own(mirror_env, monkeypatch):
    client, app, world = mirror_env
    assert _link(client, world).status_code == 200
    assert app.state.webapp_config.team_mirrors[0]["team_url"] == str(world["team"])

    with monkeypatch.context() as no_git:
        no_git.setattr(snapshot, "run_git_proc", lambda *a, **k: pytest.fail("the list ran git"))
        body = client.get("/api/team-mirror").json()
    rows = {r["project"]: r for r in body["projects"]}
    assert rows["other-app"]["status"]["state"] == "not_linked"
    assert rows["shared-app"]["status"]["state"] == "unchecked" and rows["shared-app"]["host"] == "local"
    assert body["refresh_minutes"] == 30 and body["identity"]["name"] == "Work Robot"
    assert body["default_leave_out"] == ["LICENSE"]

    checked = client.get("/api/team-mirror-status/shared-app").json()
    assert checked["state"] == "behind" and not checked["stale"]
    assert _rows(client)["shared-app"]["status"] == checked
    assert client.get("/api/team-mirror-status/other-app").status_code == 404

    # A team repo that has gone away is that row's own error, and it is kept.
    monkeypatch.setattr(snapshot, "fetch_team", _unreachable)
    assert client.get("/api/team-mirror-status/shared-app").json() == checked
    assert client.get("/api/team-mirror-status/shared-app?refresh=1").json()["state"] == "error"
    assert _rows(client)["shared-app"]["status"]["state"] == "error"


def _unreachable(*_args):
    raise snapshot.SnapshotError("fetching the team repo's main: gone")


@pytest.mark.parametrize("transport", [True, False])
def test_a_failed_publish_says_whether_it_is_worth_another_try(mirror_env, monkeypatch, transport):
    client, _, world = mirror_env
    _link(client, world)

    def drop(*_args):
        raise snapshot.SnapshotError("fetching the team repo's main: gone", transport=transport)

    monkeypatch.setattr(snapshot, "fetch_team", drop)
    refused = client.post("/api/team-mirror/shared-app/publish", json={})

    assert refused.status_code == 502
    assert refused.json() == {"detail": "fetching the team repo's main: gone", "transport": transport}


def test_publish_through_the_api_mirrors_the_files(mirror_env):
    client, _, world = mirror_env
    _link(client, world)

    held = client.post("/api/team-mirror/shared-app/publish", json={}).json()
    assert held["result"] == "needs_confirmation"
    done = client.post("/api/team-mirror/shared-app/publish", json={"confirm_team_changes": True}).json()

    assert done["result"] == "merged"
    assert files_at(world["team"], "main") == expected_files(world["personal"])
    assert _rows(client)["shared-app"]["status"]["state"] == "unchecked"
    assert client.get("/api/team-mirror-status/shared-app").json()["state"] == "up_to_date"


def test_publish_anyway_is_rechecked_by_the_server(mirror_env):
    client, _, world = mirror_env
    _link(client, world)
    write(world["personal"], "docs/guide.md", f"see {TERM}\n".encode())
    commit_all(world["personal"], "docs: guide")
    url = "/api/team-mirror/shared-app/publish"
    review = client.post("/api/team-mirror/shared-app/preview").json()["scan"]["review"]

    for off in ({}, {"publish_anyway": True}, {"publish_anyway": "not-what-was-reviewed"}):
        assert client.post(url, json={"confirm_team_changes": True, **off}).json()["result"] == "blocked"
    done = client.post(url, json={"confirm_team_changes": True, "publish_anyway": review}).json()

    assert done["result"] == "merged"
    assert files_at(world["team"], "main") == expected_files(world["personal"])


def test_the_saved_term_list_path_reaches_the_preview(mirror_env):
    client, app, world = mirror_env
    _link(client, world)
    gone = str(world["tmp"] / "gone.toml")

    assert client.post("/api/config", json={"mirror_term_list_path": f' "{gone}" '}).status_code == 200
    assert client.get("/api/config").json()["mirror_term_list_path"] == gone
    out = client.post("/api/team-mirror/shared-app/preview").json()

    assert out["scan"]["state"] == "unknown" and not out["can_publish"]
    assert gone in out["scan"]["unknown"]["term-list"]
    assert client.get("/api/team-mirror/shared-app/preview-step").json() == {"step": ""}


def test_pull_answers_for_the_linked_app(mirror_env):
    client, _, world = mirror_env
    _link(client, world)
    out = client.post("/api/team-mirror/shared-app/pull").json()
    assert (out["outcome"], out["reason"]) == ("skipped", "no remote")


def test_test_access_reports_a_wrong_url(mirror_env):
    client, _, world = mirror_env
    ok = client.post("/api/team-mirror/test-access", json={"team_url": str(world["team"])}).json()
    assert ok == {"ok": True, "error": None}
    bad = client.post("/api/team-mirror/test-access", json={"team_url": str(world["tmp"] / "nope.git")}).json()
    assert bad["ok"] is False and bad["error"].startswith("no repository at that URL")


def test_an_unlinked_or_unknown_app_is_404_and_a_bad_mode_400(mirror_env):
    client, _, world = mirror_env
    assert client.post("/api/team-mirror/shared-app/preview").status_code == 404
    assert client.put("/api/team-mirror/links/ghost", json={"team_url": str(world["team"])}).status_code == 404
    _link(client, world)
    assert client.post("/api/team-mirror/shared-app/publish", json={"mode": "force"}).status_code == 400


def test_every_route_but_the_list_is_passkey_gated():
    assert terminal_guard_level("/api/team-mirror") is None
    assert terminal_guard_level("/api/team-mirror-status/app") is None
    for path in ("/api/team-mirror/links/app", "/api/team-mirror/test-access", "/api/team-mirror/app/preview",
                 "/api/team-mirror/app/preview-step", "/api/team-mirror/app/pull", "/api/team-mirror/app/publish"):
        assert terminal_guard_level(path) == "passkey"
