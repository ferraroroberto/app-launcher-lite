"""Update (every passing move merges, majors included) and closing the bot merge requests a repo has moved past.

Git, the gate, the merge and the push run for real on throwaway repos; GitLab is a fake that
answers the ``glab`` calls from memory and serves files from the repo's own bare origin.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import unquote

import pytest

from src.clients import gh_cli, glab_cli
from src.package_sync import move as move_mod
from src.package_sync import pins
from src.package_sync.move import Context, move
from src.package_sync.run import run_all
from src.package_sync.superseded import close_superseded
from src.progress.run_tracker import RunProgress
from src.team_mirror import forge
from tests._git_helper import GIT_HEAVY, git
from tests._package_sync_repos import (
    PIN,
    PKG,
    gate_line,
    isolate_git,
    make_repo,
    make_source,
    row_of,
)

pytestmark = GIT_HEAVY
VERSIONS = ["1.0.0", "1.0.1", "1.1.0", "2.0.0"]


class FakeGitLab:
    """One project's merge requests; ``fails`` names the calls that are refused."""

    def __init__(self, origins: Path) -> None:
        self.origins = origins
        self.mrs: Dict[int, Dict[str, Any]] = {}
        self.fails: set = set()
        self.close_is_ignored = False
        self.hold = False  # a merge request stays open behind its pipeline
        self.comments: List[str] = []
        self.deleted: List[str] = []

    def add(self, number: int, head: str, *, base: str = "main", fork: bool = False) -> None:
        self.mrs[number] = {"iid": number, "source_branch": head, "target_branch": base, "state": "opened",
                            "source_project_id": 2 if fork else 1, "target_project_id": 1}

    def _call(self, args: List[str]) -> "tuple[str, str, str]":
        method = args[args.index("--method") + 1] if "--method" in args else "GET"
        project, rest = re.fullmatch(r"projects/([^/]+)/(.+)", args[1]).groups()
        name = {"GET": "list" if "?state=opened" in rest else "file" if "/files/" in rest else "view",
                "PUT": "close", "POST": "comment", "DELETE": "delete"}[method]
        return name, unquote(project), rest

    def __call__(self, args, *, host="", timeout=0, stdin_text=None) -> str:
        name, project, rest = self._call(list(args))
        assert host == "gitlab.com" and project.startswith("grp/")
        if name in self.fails:
            raise glab_cli.GlabError(f"glab {name} exited 1: refused")
        if name == "list":
            return json.dumps([m for m in self.mrs.values() if m["state"] == "opened"])
        if name == "file":
            path, ref = re.fullmatch(r"repository/files/(.+)/raw\?ref=(.+)", rest).groups()
            return git(self.origins / f"{project.split('/')[1]}.git", "show", f"{unquote(ref)}:{unquote(path)}")
        if name == "delete":
            branch = unquote(rest.split("branches/")[1])
            self.deleted.append(branch)
            bare = self.origins / f"{project.split('/')[1]}.git"
            if git(bare, "branch", "--list", branch):
                git(bare, "branch", "-D", branch)
            return ""
        if name == "comment":
            self.comments.append(json.loads(stdin_text)["body"])
            return "{}"
        mr = self.mrs[int(rest.split("/")[1])]
        if name == "close" and not self.close_is_ignored:
            assert json.loads(stdin_text) == {"state_event": "close"}
            mr["state"] = "closed"
        return json.dumps(mr)


@pytest.fixture(autouse=True)
def _own_git(tmp_path, monkeypatch):
    isolate_git(tmp_path, monkeypatch)
    origins = str(tmp_path / "origins").replace("\\", "/")
    with (tmp_path / "gitconfig").open("a", encoding="utf-8") as fh:
        fh.write(f'[url "{origins}/"]\n\tinsteadOf = https://gitlab.com/grp/\n\tinsteadOf = https://github.com/grp/\n')
    monkeypatch.setattr(move_mod, "_install", lambda row, spec, ctx: "")


@pytest.fixture
def lab(tmp_path, monkeypatch) -> FakeGitLab:
    fake = FakeGitLab(tmp_path / "origins")
    monkeypatch.setattr(glab_cli, "run", fake)
    return fake


def _repo(tmp_path: Path, source: Path, name: str = "sample-app", **over: Any) -> Path:
    repo = make_repo(tmp_path, source, name=name, **over)
    git(repo, "remote", "set-url", "origin", f"https://gitlab.com/grp/{name}.git")
    return repo


def _ctx(tmp_path: Path, **over: Any) -> Context:
    return Context(sessions=lambda: [], processes=lambda: [], journal_file=tmp_path / "journal.jsonl",
                   log_dir=tmp_path / "logs", gitlab_group="grp", **over)


def _run(tmp_path: Path, repos: List[Path], target=None, **over: Any) -> List[Dict[str, Any]]:
    progress = RunProgress()
    progress.begin(len(repos))
    return run_all([(row_of(r), target) for r in repos], _ctx(tmp_path, **over), progress, tmp_path)


def _pin_on(repo: Path, ref: str) -> str:
    return pins.pinned(PKG, git(repo, "show", f"{ref}:requirements.txt"))


def _commit_on(repo: Path, branch: str) -> None:
    git(repo, "checkout", "-q", branch)
    (repo / "fix.txt").write_text("by hand", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a fix")
    git(repo, "checkout", "-q", "main")


def test_a_passing_major_merges_and_a_failing_one_keeps_its_branch(tmp_path, lab):
    src = make_source(tmp_path)
    passes = _repo(tmp_path, src, name="passes")
    fails = _repo(tmp_path, src, name="refuses", gate=gate_line(1, out="docs ratchet: FAIL"))
    out = _run(tmp_path, [passes, fails])
    assert [r["outcome"] for r in out] == ["merged", "failed"], out
    assert out[0]["kind"] == "major" and _pin_on(tmp_path / "origins" / "passes.git", "main") == "2.0.0"
    assert out[1]["gate_failed"] and "docs ratchet: FAIL" in out[1]["reason"] and _pin_on(fails, "main") == "1.0.0"
    assert git(fails, "branch", "--list", out[1]["branch"])


def test_the_bots_own_merge_request_does_not_hold_a_move_back(tmp_path, lab):
    repo = _repo(tmp_path, make_source(tmp_path))
    lab.add(7, "ratchets-bump/v2.0.0")
    res = _run(tmp_path, [repo])[0]
    assert res["outcome"] == "merged" and _pin_on(repo, "main") == "2.0.0"
    assert res["mrs"][0]["state"] == "closed" and lab.deleted == ["ratchets-bump/v2.0.0"]


@pytest.fixture
def merge_requests(lab, tmp_path, monkeypatch) -> FakeGitLab:
    """The moves go through merge requests too: opening one records it, merging one squashes it on the origin."""
    monkeypatch.setattr(forge, "source_of", lambda origin, host="": forge.GITLAB)
    monkeypatch.setattr(forge, "remote_of", lambda url: forge.Remote(forge.GITLAB, "gitlab.com", "grp/sample-app"))

    def open_and_merge(remote, head, base, title, body, merge):
        number = len(lab.mrs) + 1
        lab.add(number, head)
        merge = merge and not lab.hold
        if merge:
            bare = tmp_path / "origins" / "sample-app.git"
            git(bare, "update-ref", f"refs/heads/{base}", git(bare, "rev-parse", head))
            lab.mrs[number]["state"] = "merged"
        return forge.PrResult(f"https://gitlab.com/x/-/merge_requests/{number}",
                              forge.MERGED if merge else forge.OPENED)

    monkeypatch.setattr(forge, "open_and_merge", open_and_merge)
    return lab


def test_a_waiting_merge_request_is_replaced_never_pushed_over(tmp_path, merge_requests):
    repo = _repo(tmp_path, make_source(tmp_path))
    merge_requests.hold = True
    first = _run(tmp_path, [repo])[0]
    assert first["outcome"] == "open" and first["url"]
    merge_requests.hold = False
    # A retry leaves its own commit here and the first one on origin: still just the pin.
    git(repo, "checkout", "-q", first["branch"])
    git(repo, "commit", "-q", "--amend", "-m", "another try")
    git(repo, "checkout", "-q", "main")
    res = _run(tmp_path, [repo])[0]
    assert res["outcome"] == "merged" and _pin_on(repo, "main") == "2.0.0", res
    assert merge_requests.mrs[1]["state"] == "closed" and merge_requests.deleted == [first["branch"]]


@pytest.mark.parametrize("fails", ["close", "view", "delete"])
def test_a_waiting_merge_request_that_stays_keeps_the_move_open(tmp_path, merge_requests, fails):
    repo = _repo(tmp_path, make_source(tmp_path))
    merge_requests.hold = True
    _run(tmp_path, [repo])
    merge_requests.hold, merge_requests.fails = False, {fails}
    res = _run(tmp_path, [repo])[0]
    assert res["outcome"] == "open" and "was not replaced" in res["reason"] and _pin_on(repo, "main") == "1.0.0"


@pytest.mark.parametrize("where", ["here", "origin"])
def test_a_waiting_branch_with_someones_work_on_it_is_never_cut_again(tmp_path, merge_requests, where):
    repo = _repo(tmp_path, make_source(tmp_path))
    merge_requests.hold = True
    branch = move(row_of(repo), "2.0.0", VERSIONS, _ctx(tmp_path)).branch
    ours = git(repo, "rev-parse", branch)
    _commit_on(repo, branch)
    if where == "origin":
        git(repo, "push", "-q", "origin", branch)
        git(repo, "branch", "-f", branch, ours)
    res = move(row_of(repo), "2.0.0", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "skipped" and "holds other work" in res.reason
    holder = repo if where == "here" else tmp_path / "origins" / "sample-app.git"
    assert git(holder, "show", f"{branch}:fix.txt") == "by hand" and merge_requests.deleted == []


def test_a_pin_newer_than_every_release_is_never_moved_back(tmp_path, lab):
    repo = _repo(tmp_path, make_source(tmp_path, ("1.0.0", "1.1.0")), pinned="1.2.0")
    res = _run(tmp_path, [repo])[0]
    assert res["outcome"] == "unknown" and "newer than every release" in res["reason"]
    assert _pin_on(repo, "main") == "1.2.0"


def test_only_the_bots_superseded_merge_requests_are_closed(tmp_path, lab):
    repo = _repo(tmp_path, make_source(tmp_path), pinned="1.1.0")
    lab.add(1, "ratchets-bump/v1.0.1")
    lab.add(2, "ratchets-bump/v1.1.0")
    lab.add(3, "ratchets-bump/v2.0.0")
    lab.add(4, "ratchets-bump/v1.0.1", fork=True)
    lab.add(5, "ratchets-bump/v1.0.1", base="release")
    lab.add(6, "helpers-bump/v1.0.1")
    lab.add(7, "ratchets-bump/v1.0.1-notes")
    out = close_superseded(row_of(repo), "grp")
    assert [(m["number"], m["state"]) for m in out] == [(1, "closed"), (2, "closed")]
    assert lab.comments == ["superseded by v1.1.0"] * 2
    assert lab.deleted == ["ratchets-bump/v1.0.1", "ratchets-bump/v1.1.0"]


def test_a_project_outside_the_group_or_not_on_gitlab_is_never_asked(tmp_path, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("GitLab was asked")

    monkeypatch.setattr(glab_cli, "run", refuse)
    repo = _repo(tmp_path, make_source(tmp_path))
    assert close_superseded(row_of(repo), "other") == [] and close_superseded(row_of(repo), "") == []
    git(repo, "remote", "set-url", "origin", "https://git.example.invalid/grp/sample-app.git")
    assert close_superseded(row_of(repo), "grp") == []


def _as_gh(lab: FakeGitLab):
    """The same project behind ``gh``: its commands in the shape ``gh`` takes them, answered from ``lab``."""
    def run(args, *, timeout):
        if args[:2] == ["pr", "list"]:
            name, rest = "list", ""
        elif args[0] == "api":
            path = args[-1].removeprefix("repos/grp/sample-app/")
            name = "delete" if "DELETE" in args else "file"
            rest = path.replace("git/refs/heads/", "branches/") if name == "delete" else path
        else:
            name, rest = args[1], args[2]
        if name in lab.fails:
            raise gh_cli.GhError(f"gh {name}: refused")
        if name == "list":
            return json.dumps([{"number": m["iid"], "headRefName": m["source_branch"], "baseRefName": m["target_branch"],
                                "isCrossRepository": m["source_project_id"] != 1}
                               for m in lab.mrs.values() if m["state"] == "opened"])
        if name == "file":
            path, ref = re.fullmatch(r"contents/(.+)\?ref=(.+)", rest).groups()
            return git(lab.origins / "sample-app.git", "show", f"{ref}:{path}")
        if name == "delete":
            lab.deleted.append(rest.removeprefix("branches/"))
        elif name == "comment":
            lab.comments.append(args[-1])
        elif name == "close" and not lab.close_is_ignored:
            lab.mrs[int(rest)]["state"] = "closed"
        return json.dumps({"state": "CLOSED" if name == "view" and lab.mrs[int(rest)]["state"] == "closed" else "OPEN"})
    return run


@pytest.mark.parametrize("host", ["gitlab.com", "github.com"])
def test_the_same_move_ends_the_same_on_either_host(tmp_path, lab, monkeypatch, host):
    """One run, one outcome: merged and pushed, the bot's superseded request closed and its branch deleted."""
    monkeypatch.setattr(gh_cli, "run", _as_gh(lab))
    monkeypatch.setattr(move_mod, "_on_gitlab", lambda row, ctx: False)  # the merge request leg has its own tests
    repo = _repo(tmp_path, make_source(tmp_path))
    git(repo, "remote", "set-url", "origin", f"https://{host}/grp/sample-app.git")
    lab.add(1, "ratchets-bump/v1.1.0")
    lab.add(2, "ratchets-bump/v1.1.0", fork=True)
    res = _run(tmp_path, [repo])[0]
    assert res["outcome"] == "merged" and _pin_on(tmp_path / "origins" / "sample-app.git", "main") == "2.0.0"
    assert [(m["number"], m["state"]) for m in res["mrs"]] == [(1, "closed")] and lab.mrs[2]["state"] == "opened"
    assert lab.comments == ["superseded by v2.0.0"] and lab.deleted == ["ratchets-bump/v1.1.0"]


@pytest.mark.parametrize("fails, ignored", [({"list"}, False), ({"file"}, False), ({"close"}, False), (set(), True)])
def test_a_github_close_that_is_not_confirmed_is_unknown(tmp_path, lab, monkeypatch, fails, ignored):
    monkeypatch.setattr(gh_cli, "run", _as_gh(lab))
    repo = _repo(tmp_path, make_source(tmp_path), pinned="2.0.0")
    git(repo, "remote", "set-url", "origin", "https://github.com/grp/sample-app.git")
    lab.add(1, "ratchets-bump/v1.1.0")
    lab.fails, lab.close_is_ignored = fails, ignored
    assert [m["state"] for m in close_superseded(row_of(repo), "")] == ["unknown"] and lab.deleted == []


def test_a_pin_that_was_never_pushed_closes_nothing(tmp_path, lab):
    repo = _repo(tmp_path, make_source(tmp_path))
    (repo / "requirements.txt").write_text(PIN.format(v="1.1.0") + "\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "local only")
    lab.add(1, "ratchets-bump/v1.1.0")
    assert row_of(repo).pinned == "1.1.0" and close_superseded(row_of(repo), "grp") == []
    assert lab.mrs[1]["state"] == "opened"


@pytest.mark.parametrize("fails, ignored", [
    ({"list"}, False), ({"file"}, False), ({"close"}, False), ({"view"}, False), (set(), True),
])
def test_a_close_that_is_not_confirmed_is_unknown_and_keeps_the_branch(tmp_path, lab, fails, ignored):
    repo = _repo(tmp_path, make_source(tmp_path), pinned="2.0.0")
    lab.add(1, "ratchets-bump/v1.1.0")
    lab.fails, lab.close_is_ignored = fails, ignored
    res = _run(tmp_path, [repo])[0]
    assert res["outcome"] == "current" and [m["state"] for m in res["mrs"]] == ["unknown"]
    assert res["mrs"][0]["note"] in res["reason"] and "closed !" not in res["reason"]
    assert lab.deleted == [] and lab.comments == []


@pytest.mark.parametrize("fails, said", [("delete", "was not deleted"), ("comment", "was not posted")])
def test_what_did_not_follow_a_confirmed_close_is_said(tmp_path, lab, fails, said):
    repo = _repo(tmp_path, make_source(tmp_path), pinned="2.0.0")
    lab.add(1, "ratchets-bump/v1.1.0")
    lab.fails = {fails}
    res = _run(tmp_path, [repo])[0]
    assert res["mrs"][0]["state"] == "closed" and said in res["reason"]


def test_a_revert_closes_no_merge_request(tmp_path, lab):
    repo = _repo(tmp_path, make_source(tmp_path), pinned="1.1.0")
    lab.add(1, "ratchets-bump/v1.0.0")
    res = _run(tmp_path, [repo], target="1.0.1")[0]
    assert res["outcome"] == "merged" and res["mrs"] == [] and lab.mrs[1]["state"] == "opened"
