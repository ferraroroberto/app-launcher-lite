"""The Board's plan keeps only rows of the configured GitLab group (#806).

A real refresh through a faked ``glab`` fills the group's project list, then
``GET /api/board/chief-plan`` is read: a repo outside the group is left out, a
group repo stays, and an unread list hides nothing.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from src.clients import gitlab as forge
from src.clients import glab_cli

_PLAN = {
    "version": 1, "updated_at": "2026-11-29T09:00:00Z",
    "lanes": [{"repo": "tool", "item": "#1", "status": "building"},
              {"repo": "public-clone", "item": "#2", "status": "building"}],
    # tool#7 is in the group but not an open issue the Board fetched.
    "queue": [{"repo": "tool", "ref": "#7", "title": "new", "status": "queued"},
              {"repo": "public-clone", "ref": "#3", "title": "theirs", "status": "parked"}],
    "waiting_on_owner": [{"text": "Theirs?", "ref": "public-clone#3"},
                         {"text": "Fleet-wide?"},
                         {"text": "Ours?", "repo": "Tool"}],
}
_PROJECT = {"id": 1, "path": "tool", "builds_access_level": "disabled"}


@pytest.fixture
def read_plan(webapp_client, monkeypatch):
    """``read(projects)``: refresh with that group project list (``None``: the
    read fails), then the plan route's answer. ``read()``: no refresh yet."""
    client, app, _ = webapp_client
    app.state.webapp_config.gitlab_group = "grp"
    Path(app.state.webapp_config.chief_plan_file).write_text(json.dumps(_PLAN), encoding="utf-8")
    forge.reset_cache()

    def read(projects=...):
        if projects is ...:
            return client.get("/api/board/chief-plan").json()

        def run(argv, **kwargs):
            path = argv[argv.index("api") + 1]
            listing = "/projects?" in path
            if listing and projects is None:
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="403 Forbidden")
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps(projects if listing else []), stderr="")

        monkeypatch.setattr(glab_cli.subprocess, "run", run)
        forge.refresh("grp", app.state.webapp_config.gitlab_host)
        return client.get("/api/board/chief-plan").json()

    yield read
    forge.reset_cache()


def _repos(plan):
    return [row["repo"] for row in plan["lanes"]], [row["repo"] for row in plan["queue"]]


def test_a_repo_outside_the_group_is_left_out(read_plan):
    plan = read_plan([_PROJECT])
    assert _repos(plan) == (["tool"], ["tool"])
    assert [w["text"] for w in plan["waiting_on_owner"]] == ["Fleet-wide?", "Ours?"]
    # An id-less question keeps the key its place in the chief's file gives it.
    assert [w["position"] for w in plan["waiting_on_owner"]] == [1, 2]
    assert not any(row.get("group_unknown") for row in [*plan["lanes"], *plan["queue"]])


def _whys(plan):
    return {row.get("group_unknown_why") for row in [*plan["lanes"], *plan["queue"]]}


def test_before_the_first_refresh_the_check_is_loading_not_unknown(read_plan):
    plan = read_plan()
    assert _repos(plan) == (["tool", "public-clone"], ["tool", "public-clone"])
    assert _whys(plan) == {"loading"}
    # The refresh landing settles it, with nothing carried over.
    assert _whys(read_plan([_PROJECT])) == {None}


@pytest.mark.parametrize(("projects", "why"), [
    (None, "failed"),  # the list read failed
    ([], "empty"),  # a list with nothing in it proves nothing
    ([{**_PROJECT, "id": n, "path": f"p{n}"} for n in range(100)], "full"),  # there may be more
])
def test_unknown_membership_keeps_every_row_and_says_so(read_plan, projects, why):
    plan = read_plan(projects)
    assert _whys(plan) == {why}
    assert _repos(plan) == (["tool", "public-clone"], ["tool", "public-clone"])
    assert len(plan["waiting_on_owner"]) == 3
    assert all(row["group_unknown"] for row in [*plan["lanes"], *plan["queue"]])
    assert [w.get("group_unknown", False) for w in plan["waiting_on_owner"]] == [True, False, True]
