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
    assert [c["args"][:2] for c in fake.calls] == [["mr", "create"], ["mr", "merge"], ["mr", "view"]]
    assert all(c["env"]["GITLAB_HOST"] == "gitlab.team.test" for c in fake.calls)


def test_a_web_urls_port_stays_and_an_ssh_port_does_not():
    assert forge.remote_of("https://user@gitlab.team.test:8443/grp/app.git").web_url == (
        "https://gitlab.team.test:8443/grp/app")
    assert forge.remote_of("ssh://git@gitlab.team.test:2222/grp/app.git").web_url == (
        "https://gitlab.team.test/grp/app")
