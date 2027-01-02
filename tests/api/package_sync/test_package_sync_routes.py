"""/api/package-sync: the list, a background run counted to its end, one run at a time, revert, the gate."""

from __future__ import annotations

import threading
import time

import pytest

from app.webapp.routers.machine import package_sync as router_mod
from src.middleware.routes import terminal_guard_level
from src.package_sync import listing as listing_mod
from src.package_sync import move as move_mod
from src.package_sync import release_setup, second_host_publish
from src.webapp_config import load_webapp_config, update_webapp_config
from tests._git_helper import GIT_HEAVY, git
from tests._package_sync_repos import (
    add_helpers,
    gate_line,
    isolate_git,
    make_repo,
    make_source,
    row_of,
)
from tests._pc_trust import treat_testclient_as_pc

pytestmark = GIT_HEAVY


@pytest.fixture
def sync_env(webapp_client, tmp_path, monkeypatch):
    treat_testclient_as_pc(monkeypatch)
    isolate_git(tmp_path, monkeypatch)
    monkeypatch.setenv("APP_LAUNCHER_LITE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(move_mod, "_install", lambda row, spec, ctx: "")
    monkeypatch.setattr(router_mod, "_sessions", lambda cfg: [])
    monkeypatch.setattr(move_mod.preflight, "process_rows", lambda: [])
    listing_mod.clear_versions()
    # Each repo pushes to a local folder, so it says where it is from here: a GitLab project,
    # or GitHub for a name that starts with "hub-".
    monkeypatch.setattr(listing_mod, "origin_url", lambda path: (
        f"https://{'github.com' if path.name.startswith('hub-') else 'gitlab.com'}/grp/{path.name}.git"))
    src = make_source(tmp_path, ("1.0.0", "1.0.1"))
    make_repo(tmp_path, src, name="pins-it")
    (tmp_path / "projects" / "no-pin" / ".git").mkdir(parents=True)
    client, app, _ = webapp_client
    app.state.webapp_config = update_webapp_config(projects_dir=str(tmp_path / "projects"))
    yield client


def _wait(client, run):
    for _ in range(600):
        snap = client.get("/api/package-sync-progress").json()
        if snap["run"] == run and snap["state"] == "done":
            return snap
        time.sleep(0.1)
    raise AssertionError("the run did not end")


def test_the_list_names_each_pinning_repo_with_its_pin_and_the_latest(sync_env):
    body = sync_env.get("/api/package-sync").json()
    assert [(r["name"], r["pinned"], r["latest"]) for r in body["repos"]] == \
        [("pins-it", "1.0.0", "1.0.1")]
    assert body["packages"] == [
        {"name": "fleet-helpers", "latest": None, "error": None, "repos": 0},
        {"name": "fleet-ratchets", "latest": "1.0.1", "error": None, "repos": 1, "host": "another source"}]


def test_a_run_goes_on_in_the_background_and_a_second_start_is_refused(sync_env, monkeypatch):
    release = threading.Event()
    real = move_mod.move

    def held(*args, **kwargs):
        release.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr("src.package_sync.run.move", held)
    started = sync_env.post("/api/package-sync/run", json={})
    assert started.status_code == 200 and started.json()["state"] == "running"
    assert sync_env.post("/api/package-sync/run", json={}).status_code == 409
    release.set()
    snap = _wait(sync_env, started.json()["run"])
    assert [(r["name"], r["outcome"]) for r in snap["results"]] == [("pins-it", "merged")]
    row = sync_env.get("/api/package-sync").json()["repos"][0]
    assert (row["pinned"], row["revert_to"]) == ("1.0.1", "1.0.0")
    back = sync_env.post("/api/package-sync/revert/pins-it")
    assert back.status_code == 200
    assert _wait(sync_env, back.json()["run"])["results"][0]["to"] == "1.0.0"


def test_a_pair_moves_only_that_package_in_only_that_repo(sync_env, tmp_path, monkeypatch):
    src, url = tmp_path / "release-source", "/api/package-sync/run"
    repos = [tmp_path / "projects" / "pins-it", make_repo(tmp_path, src, name="left-alone")]
    for repo in repos:
        add_helpers(repo, src, gate=gate_line(0))

    def pins():
        return [row_of(r, p).pinned for r in repos for p in ("fleet-helpers", "fleet-ratchets")]

    monkeypatch.setattr(router_mod, "_RUN", router_mod.RunProgress())
    # A request that does not name listed pairs is refused, never widened to every repo.
    for bad, code in (([], 400), ("pins-it", 400), ([{"id": "pins-it"}], 400),
                      ([{"id": "pins-it", "package": "nothing"}], 404)):
        assert sync_env.post(url, json={"pairs": bad}).status_code == code
    release = threading.Event()
    real = move_mod.move
    monkeypatch.setattr("src.package_sync.run.move", lambda *a, **k: release.wait(30) and real(*a, **k))
    one = {"pairs": [{"id": "pins-it", "package": "fleet-helpers"}]}
    started = sync_env.post(url, json=one).json()
    refused = sync_env.post(url, json=one)
    assert (refused.status_code, refused.json()["detail"]) == (409, router_mod.BUSY)
    release.set()
    results = _wait(sync_env, started["run"])["results"]
    assert [(r["name"], r["package"], r["outcome"]) for r in results] == [("pins-it", "fleet-helpers", "merged")]
    assert pins() == ["1.0.1", "1.0.0", "1.0.0", "1.0.0"]


def test_only_a_gitlab_repos_packages_are_ever_moved(sync_env, tmp_path, monkeypatch):
    make_repo(tmp_path, tmp_path / "release-source", name="hub-app")
    monkeypatch.setattr(router_mod, "_RUN", router_mod.RunProgress())
    rows = sync_env.get("/api/package-sync").json()["repos"]
    assert {r["name"]: r["forge"] for r in rows} == {"hub-app": "github", "pins-it": "gitlab"}
    pair = {"pairs": [{"id": "hub-app", "package": "fleet-ratchets"}]}
    for url, body, code in (("/api/package-sync/run", pair, 409), ("/api/package-sync/run", {"ids": ["hub-app"]}, 400),
                            ("/api/package-sync/revert/hub-app", None, 409)):
        assert sync_env.post(url, json=body).status_code == code
    # A full update walks the GitLab repo alone.
    started = sync_env.post("/api/package-sync/run", json={}).json()
    assert [r["name"] for r in _wait(sync_env, started["run"])["results"]] == ["pins-it"]
    assert row_of(tmp_path / "projects" / "hub-app").pinned == "1.0.0"


def test_starting_a_run_is_passkey_gated_and_the_reads_are_not():
    assert terminal_guard_level("/api/package-sync/run") == "passkey"
    assert terminal_guard_level("/api/package-sync/revert/x") == "passkey"
    assert terminal_guard_level("/api/package-sync/restart/x") == "passkey"
    assert terminal_guard_level("/api/package-sync") != "passkey"
    assert terminal_guard_level("/api/package-sync-progress") != "passkey"


def test_a_restart_runs_only_where_the_last_run_offered_one(sync_env, monkeypatch):
    calls = []
    monkeypatch.setattr(router_mod, "restart", lambda row, target, ctx: calls.append((row.name, target)))
    url = "/api/package-sync/restart/pins-it?package=fleet-ratchets"
    assert sync_env.post(url).status_code == 404
    offered = {"state": "done", "run": 1, "results": [
        {"id": "pins-it", "package": "fleet-ratchets", "to": "1.0.1", "restart": "tray"}]}
    monkeypatch.setattr(router_mod, "_snapshot", lambda: offered)
    assert calls == []  # nothing restarts until asked
    assert sync_env.post(url).status_code == 200
    assert calls == [("pins-it", "1.0.1")]


def test_a_failed_move_is_filed_once_and_handed_to_the_chief(sync_env, monkeypatch):
    filed, told = [], []
    monkeypatch.setattr(router_mod.gitlab, "open_issue_titled",
                        lambda group, repo, title, host="": filed[0][3] if filed else None)

    def create(group, repo, title, body, host="", labels=()):
        filed.append((f"{group}/{repo}", title, body, f"https://example.invalid/{group}/{repo}/-/issues/7"))
        return filed[-1][3]

    monkeypatch.setattr(router_mod.gitlab, "create_issue", create)
    monkeypatch.setattr(router_mod.fix_filed, "publish_fix_filed",
                        lambda inbox, repo, number, *a, **k: told.append((repo, number)) or "sent")
    monkeypatch.setattr(move_mod, "_install", lambda row, spec, ctx: "no matching distribution")
    url = "/api/package-sync/fix/pins-it?package=fleet-ratchets"
    assert sync_env.post(url).status_code == 404
    run = sync_env.post("/api/package-sync/run", json={}).json()["run"]
    result = _wait(sync_env, run)["results"][0]
    assert result["checks"] == ["install failed: no matching distribution"]
    refused = sync_env.post(url)  # its origin is a local folder, not a project of the group
    assert refused.status_code == 409 and filed == []
    monkeypatch.setattr(router_mod, "origin_url", lambda path: "https://gitlab.com/grp/sub/pins-it.git")
    cfg = sync_env.app.state.webapp_config
    monkeypatch.setattr(cfg, "gitlab_group", "grp")
    first, second = sync_env.post(url).json(), sync_env.post(url).json()
    assert (first["existed"], first["number"], first["chief"], second["existed"]) == (False, 7, "sent", True)
    assert len(filed) == 1 and filed[0][0] == "grp/sub/pins-it" and filed[0][2] == result["fix_prompt"]
    assert told == [("pins-it", 7)] * 2
    assert terminal_guard_level("/api/package-sync/fix/pins-it") == "passkey"


def test_retry_skipped_runs_only_the_skipped_pairs_and_keeps_the_other_results(sync_env, tmp_path, monkeypatch):
    url = "/api/package-sync/retry-skipped"
    monkeypatch.setattr(router_mod, "_RUN", router_mod.RunProgress())
    assert sync_env.post(url).status_code == 404
    make_repo(tmp_path, tmp_path / "release-source", name="was-busy")
    live = [{"project_dir": str(tmp_path / "projects" / "was-busy"), "turn_status": "working"}]
    monkeypatch.setattr(router_mod, "_sessions", lambda cfg: live)
    first_run = sync_env.post("/api/package-sync/run", json={}).json()["run"]
    first = {r["name"]: r for r in _wait(sync_env, first_run)["results"]}
    assert {n: r["outcome"] for n, r in first.items()} == {"pins-it": "merged", "was-busy": "skipped"}
    live.clear()
    again = sync_env.post(url).json()
    assert again["total"] == 1 and again["results"] == [first["pins-it"]]
    assert [i["name"] for i in again["items"]] == ["was-busy"]
    last = {r["name"]: r for r in _wait(sync_env, again["run"])["results"]}
    assert last["was-busy"]["outcome"] == "merged" and last["pins-it"] == first["pins-it"]
    assert terminal_guard_level(url) == "passkey"


def test_the_second_hosts_releases_are_off_until_set_and_a_publish_excludes_an_update(sync_env, tmp_path, monkeypatch):
    assert sync_env.get("/api/package-sync-releases").json()["configured"] is False
    assert sync_env.post("/api/package-sync/publish-releases").status_code == 409
    assert "release publisher" in sync_env.get("/api/package-sync-releases").json()["why"]
    assert terminal_guard_level("/api/package-sync/publish-releases") == "passkey"
    src = tmp_path / "release-source"
    for name in ("origin", "second"):
        git(tmp_path, "init", "-q", "--bare", str(tmp_path / f"{name}.git"))
        git(src, "remote", "add", name, str(tmp_path / f"{name}.git"))
    git(src, "push", "-q", "origin", "--tags")
    sync_env.app.state.webapp_config = update_webapp_config(release_checkout=str(src), release_second_remote="second")
    body = sync_env.get("/api/package-sync-releases").json()
    assert (body["remote"], body["error"]) == ("second", None)
    # The latest release, and the older one a listed project pins.
    assert [(r["tag"], r["state"]) for r in body["releases"]] == [
        ("ratchets-v1.0.1", "missing-tag"), ("ratchets-v1.0.0", "missing-tag")]

    # A repair names its releases, and does not start while the publisher is not seen to send digests.
    assert sync_env.post("/api/package-sync/publish-releases", json={"repair": True}).status_code == 422
    refused = sync_env.post("/api/package-sync/publish-releases", json={"repair": True, "tags": ["ratchets-v1.0.1"]})
    assert refused.status_code == 409 and "pull the release checkout" in refused.json()["detail"]

    hold, sent = threading.Event(), []
    monkeypatch.setattr(second_host_publish, "publish_one",
                        lambda target, release, gitlab_host, steps: hold.wait(30) and sent.append(release.tag) or {"tag": release.tag, "state": "x", "detail": ""})
    assert sync_env.post("/api/package-sync/publish-releases").json()["state"] == "running"
    refused = sync_env.post("/api/package-sync/run", json={})
    assert (refused.status_code, refused.json()["detail"]) == (409, router_mod.PUBLISHING)
    assert sync_env.post("/api/package-sync/publish-releases").status_code == 409
    hold.set()
    for _ in range(300):
        if sync_env.get("/api/package-sync-releases").json()["run"]["state"] == "done":
            break
        time.sleep(0.1)
    assert sent == ["ratchets-v1.0.1"]
    (item,) = sync_env.get("/api/package-sync-releases").json()["run"]["items"]
    assert (item["id"], {step["state"] for step in item["steps"]}) == ("ratchets-v1.0.1", {"not-run"})


def test_the_second_host_is_set_from_settings_and_kept(sync_env, tmp_path, monkeypatch):
    monkeypatch.setattr(release_setup, "glab_state", lambda host: release_setup.UNKNOWN)
    src = tmp_path / "release-source"
    for name in ("origin", "second"):
        git(tmp_path, "init", "-q", "--bare", str(tmp_path / f"{name}.git"))
        git(src, "remote", "add", name, str(tmp_path / f"{name}.git"))
    saved = sync_env.post("/api/config", json={"release_checkout": f' "{src}" ', "release_second_remote": "second"})
    assert saved.status_code == 200
    kept = load_webapp_config()
    assert (kept.release_checkout, kept.release_source_remote, kept.release_second_remote) == (str(src), "origin", "second")
    body = sync_env.get("/api/package-sync-releases/setup").json()
    assert (body["checkout"], body["checkout_detected"], body["second"]) == (str(src), False, "second")
    assert sorted(body["remotes"]) == ["origin", "second"]
    assert body["glab"] == {"state": "unknown", "host": ""}  # a local folder is no web host
    assert sync_env.get("/api/package-sync-releases").json()["configured"] is True
    # A caller that is neither this PC nor on the tailnet cannot name what Publish runs.
    monkeypatch.setattr("src.middleware.trust.is_pc_itself", lambda host, headers: False)
    assert sync_env.post("/api/config", json={"release_checkout": str(tmp_path)}).status_code == 403
