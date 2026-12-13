"""An app copy against its own origin: what a preview says and scans, and what the pull will touch.

The repos are tests/_team_mirror_repos.py's pair plus a bare origin for the
personal one; every name is invented.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.team_mirror import publish
from src.team_mirror.links import MirrorLink
from tests._git_helper import GIT_HEAVY
from tests._team_mirror_repos import LEAVE_OUT, TERM, commit_all, g, make_world, write

pytestmark = GIT_HEAVY


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A personal checkout of its own origin, whose main holds a listed word."""
    w = make_world(tmp_path, monkeypatch)
    personal, remote, other = w["personal"], tmp_path / "origin.git", tmp_path / "other"
    write(personal, "docs/guide.md", f"see {TERM}\n".encode())
    commit_all(personal, "docs: guide")
    g(tmp_path, "clone", "-q", "--bare", str(personal), str(remote))
    g(personal, "remote", "add", "origin", str(remote))
    g(personal, "fetch", "-q", "origin")
    g(tmp_path, "clone", "-q", str(remote), str(other))
    link = MirrorLink("shared-app", str(w["team"]), "main", LEAVE_OUT)
    w.update(remote=remote, other=other, ctx=publish.Context(
        "shared-app", personal, link, scratch_root=tmp_path / "scratch",
        state_path=tmp_path / "state.json", status_path=tmp_path / "status.json"))
    return w


def _fix_upstream(world) -> None:
    """The listed word leaves the origin's main; the personal checkout is not told."""
    other = world["other"]
    (other / "docs" / "guide.md").unlink()
    commit_all(other, "docs: drop the guide")
    g(other, "push", "-q", "origin", "main")


_UNREAD = {"state": "unknown", "behind": 0, "can_pull": False, "reason": "its origin could not be fetched"}


def _lose_the_origin(world) -> None:
    g(world["personal"], "remote", "set-url", "origin", str(world["tmp"] / "gone.git"))


def _head(repo: Path) -> str:
    return g(repo, "rev-parse", "HEAD")


def test_a_current_copy_says_current(world):
    out = publish.preview(world["ctx"])
    assert out["origin"] == {"state": "current", "behind": 0, "can_pull": False, "reason": ""}
    assert out["scan"]["state"] == "blocked"


def test_a_lagging_copy_is_behind_and_scanned_at_its_origins_main(world):
    _fix_upstream(world)
    before = _head(world["personal"])

    out = publish.preview(world["ctx"])

    assert out["origin"] == {"state": "behind", "behind": 1, "can_pull": True, "reason": ""}
    assert out["scan"]["state"] == "clear"  # what the origin already fixed no longer blocks
    assert _head(world["personal"]) == before  # a preview never moves the checkout


def test_a_clean_lagging_copy_is_fast_forwarded(world):
    _fix_upstream(world)
    publish.preview(world["ctx"])

    assert publish.pull(world["ctx"])["outcome"] == "pulled"

    assert _head(world["personal"]) == _head(world["other"])
    assert publish.preview(world["ctx"])["origin"]["state"] == "current"


@pytest.mark.parametrize("how", ["dirty", "diverged"])
def test_a_copy_that_is_not_a_clean_fast_forward_only_gets_the_hint(world, how):
    personal = world["personal"]
    _fix_upstream(world)
    write(personal, "app/util.py", b"X = 9\n")
    if how == "diverged":
        commit_all(personal, "fix: local only")
    before = _head(personal)

    assert publish.preview(world["ctx"])["origin"] == {"state": "behind", "behind": 1, "can_pull": False, "reason": ""}
    out = publish.pull(world["ctx"])

    assert (out["outcome"], out["reason"]) == ("skipped", how)
    assert _head(personal) == before
    assert (personal / "app" / "util.py").read_bytes() == b"X = 9\n"


def test_a_failed_fetch_is_unknown_never_current(world):
    ctx = world["ctx"]
    assert publish.publish(ctx, confirm_team_changes=True, publish_anyway=publish.preview(ctx)["scan"]["review"])[
        "result"] == "merged"
    _lose_the_origin(world)

    preview = publish.preview(ctx)
    assert preview["up_to_date"] and preview["origin"] == _UNREAD
    assert publish.publish(ctx) == {"result": "up_to_date", "origin": _UNREAD}
    assert publish.pull(ctx)["reason"] == "fetch failed"


def test_a_lag_already_seen_stays_reported_when_the_fetch_fails(world):
    """Still as unknown, and with no pull."""
    personal, ctx = world["personal"], world["ctx"]
    _lose_the_origin(world)
    g(world["other"], "commit", "-q", "--allow-empty", "-m", "chore: later")
    g(world["other"], "push", "-q", "origin", "main")
    g(personal, "fetch", "-q", str(world["remote"]), "+refs/heads/main:refs/remotes/origin/main")
    assert publish.preview(ctx)["origin"] == {**_UNREAD, "behind": 1}


def test_a_folder_with_no_origin_has_nothing_to_lag(world):
    g(world["personal"], "remote", "remove", "origin")
    assert publish.preview(world["ctx"])["origin"]["state"] == "no_origin"
