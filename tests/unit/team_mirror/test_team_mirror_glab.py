"""Publishing to a GitLab team repo when the webapp runs from a GitHub checkout.

The fake ``glab`` behaves as the real one did live: ``mr create`` consults the
git remotes of its working directory, and a bare path names no host.
"""

from __future__ import annotations

import os

from src.git_utils import run_git
from src.team_mirror import forge
from tests._fake_glab import FakeGlab

_MR = "https://gitlab.team.test/grp/sub/app/-/merge_requests/7"


def test_publish_opens_and_merges_from_a_github_checkout(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    assert run_git(checkout, ["init", "-q"]) is not None
    assert run_git(checkout, ["remote", "add", "origin", "https://github.com/someone/app.git"]) is not None
    monkeypatch.chdir(checkout)

    def answer(args):
        cwd = fake.calls[-1].get("cwd") or os.getcwd()
        if run_git(cwd, ["remote"]):
            return 1, "", "Configured remotes: github.com."
        if args[args.index("--repo") + 1] != "https://gitlab.team.test/grp/sub/app":
            return 1, "", "--repo does not name the host"
        return 0, '{"state": "merged"}' if args[1] == "view" else f"{_MR}\n", ""

    fake = FakeGlab(monkeypatch, answer)
    remote = forge.remote_of("git@gitlab.team.test:grp/sub/app.git")
    result = forge.open_and_merge(remote, "mirror/x", "main", "Title", "Body", merge=True)
    assert (result.url, result.merged, result.note) == (_MR, True, "")
    assert [c["args"][:2] for c in fake.calls] == [["mr", "create"], ["mr", "view"], ["mr", "merge"], ["mr", "view"]]
    assert all(c["env"]["GITLAB_HOST"] == "gitlab.team.test" for c in fake.calls)


def test_a_web_urls_port_stays_and_an_ssh_port_does_not():
    assert forge.remote_of("https://user@gitlab.team.test:8443/grp/app.git").web_url == (
        "https://gitlab.team.test:8443/grp/app")
    assert forge.remote_of("ssh://git@gitlab.team.test:2222/grp/app.git").web_url == (
        "https://gitlab.team.test/grp/app")


def _merge_world(monkeypatch, statuses, *, auto_merges=False):
    """A fake GitLab whose request reads each of ``statuses`` in turn, the last one for good.

    Like the real merge endpoint, ``mr merge`` answers 405 unless the request is
    ``mergeable`` at that moment, or (``auto_merges``) is waiting on its pipeline.
    """
    seen = list(statuses)
    merged = []
    monkeypatch.setattr(forge, "_sleep", lambda seconds: None)

    def answer(args):
        if args[:2] == ["mr", "create"]:
            return 0, f"{_MR}\n", ""
        status = seen[0] if len(seen) == 1 else seen.pop(0)
        if args[:2] == ["mr", "merge"]:
            if status == "mergeable":
                merged.append(True)
                return 0, "", ""
            if auto_merges and status in ("ci_must_pass", "ci_still_running"):
                return 0, "", ""
            return 1, "", f"PUT {_MR}/merge: 405 {{message: 405 Method Not Allowed}}"
        state = "merged" if merged else "opened"
        return 0, f'{{"state": "{state}", "detailed_merge_status": "{status}"}}', ""

    fake = FakeGlab(monkeypatch, answer)
    remote = forge.remote_of("https://gitlab.team.test/grp/app.git")
    return fake, lambda: forge.open_and_merge(remote, "mirror/x", "main", "Title", "Body", merge=True)


def test_a_request_mergeable_at_once_merges(monkeypatch):
    fake, publish = _merge_world(monkeypatch, ["mergeable"])
    assert publish().result == forge.MERGED
    assert [c["args"][1] for c in fake.calls] == ["create", "view", "merge", "view"]


def test_a_request_still_being_checked_is_merged_once_gitlab_has_checked_it(monkeypatch):
    _, publish = _merge_world(monkeypatch, ["unchecked", "checking", "mergeable"])
    result = publish()
    assert (result.result, result.note) == (forge.MERGED, "")


def test_a_request_waiting_on_its_pipeline_is_set_to_merge_when_it_passes(monkeypatch):
    _, publish = _merge_world(monkeypatch, ["checking", "ci_must_pass"], auto_merges=True)
    assert publish().result == forge.QUEUED


def test_a_blocker_is_reported_by_name_and_no_merge_is_tried(monkeypatch):
    fake, publish = _merge_world(monkeypatch, ["not_approved"])
    result = publish()
    assert result.result == forge.OPENED
    assert "approv" in result.note and "405" not in result.note
    assert "merge" not in [c["args"][1] for c in fake.calls]


def test_a_request_gitlab_never_finishes_checking_says_so_not_only_405(monkeypatch):
    _, publish = _merge_world(monkeypatch, ["checking"])
    result = publish()
    assert result.result == forge.OPENED
    assert "still checking" in result.note


def test_a_405_on_a_request_that_read_mergeable_is_explained():
    reason = forge._refusal_reason("mergeable", "glab mr merge exited 1: 405 Method Not Allowed")
    assert reason.startswith("GitLab could not merge it at that moment")


def test_a_rebase_blocker_names_the_merge_method_setting(monkeypatch):
    _, publish = _merge_world(monkeypatch, ["need_rebase"])
    result = publish()
    assert result.result == forge.OPENED
    assert "fast-forward" in result.note and "rebase" in result.note


def test_a_failed_pipeline_is_named_rather_than_auto_merge():
    refusal = "glab mr merge exited 1: this merge request requires a passing pipeline before merging."
    assert forge._refusal_reason("ci_must_pass", refusal, "failed").startswith("its pipeline failed")
    assert "auto-merge could not be set" in forge._refusal_reason("ci_must_pass", refusal, "running")
