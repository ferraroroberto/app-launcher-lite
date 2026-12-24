"""The worktree sweep: what it removes, lists, keeps and refuses.

The Copilot folder is stood in for (its own suite covers the classes and the
safe remover), so no test can scan or remove a real worktree. ``facts`` runs
against a throwaway repository.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.webapp import worktree_sweep
from src.subprocess_flags import NO_WINDOW
from src.worktrees.contract import (
    Finding,
    SweepContract,
    SweepFailed,
    SweepUnavailable,
    refusal_reason,
)
from src.worktrees.facts import Facts, read_facts
from src.worktrees.service import Refused, Settings, WorktreeSweep

SETTINGS = Settings("copilot", "projects")
_FACTS = Facts(branch="feat/x", files=2, unpushed=1, ahead=1, mark="m1")


def _finding(root: Path, name: str, cls: str, evidence: str = "") -> Finding:
    (root / name).mkdir()
    (root / name / ".git").write_text("gitdir: elsewhere")
    repo, number = SweepContract.parse_name(name)
    return Finding(name, root / name, cls, evidence, repo=repo, number=number,
                   issue="closed", closed_at="2026-11-21T10:00:00Z")


class _Contract(SweepContract):
    def __init__(self, findings: list) -> None:
        self.findings, self.removed, self.held = findings, [], None

    def scan(self, root, cards, *, apply, keep=()):
        for finding in self.findings:
            kept = os.path.normcase(str(finding.path)) in keep
            if apply and finding.cls == "finished" and finding.path.exists() and not kept:
                self.remove(finding.path)
                finding.outcome = "REMOVED"
        return self.findings

    def holder(self, path, cards):
        return self.held

    def remove(self, path):
        self.removed.append(path.name)
        (path / ".git").unlink()
        path.rmdir()
        return 0, ""


@pytest.fixture
def rig(tmp_path):
    contract = _Contract([
        _finding(tmp_path, "demo-wt-1", "finished"),
        _finding(tmp_path, "demo-wt-2", "has-work"),
        _finding(tmp_path, "demo-wt-3", "unknown", "PR state not established"),
        _finding(tmp_path, "demo-wt-4", "in-use"),
    ])
    facts = {"now": _FACTS}

    def build() -> WorktreeSweep:
        return WorktreeSweep(
            load=lambda _dir: contract, facts=lambda _path: facts["now"],
            keeps_file=tmp_path / "keeps.json",
        )

    return SimpleNamespace(contract=contract, facts=facts, build=build, sweep=build())


def _row(sweep: WorktreeSweep, name: str) -> dict:
    return next(r for r in sweep.section()["items"] if r["name"] == name)


def test_a_pass_removes_only_finished_and_lists_the_rest(rig, caplog):
    assert rig.sweep.section()["state"] == "unread"
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    assert rig.contract.removed == []

    with caplog.at_level(logging.INFO):
        rig.sweep.run_pass(SETTINGS, lambda: [], apply=True)
    assert rig.contract.removed == ["demo-wt-1"]
    assert "removed demo-wt-1" in caplog.text
    section = rig.sweep.section()
    assert section["state"] == "ok"
    assert [(r["name"], r["state"]) for r in section["items"]] == [
        ("demo-wt-2", "has-work"), ("demo-wt-3", "unknown")]
    work, unknown = section["items"]
    assert (work["repo"], work["number"], work["files"], work["issue"]) == ("demo", 2, 2, "closed")
    assert unknown["why"] == "PR state not established"


@pytest.mark.parametrize("error,state", [
    (SweepUnavailable("no sweep"), "unavailable"),
    (SweepFailed("a state file could not be read"), "unknown"),
    (OSError(), "unknown"),
])
def test_a_pass_that_cannot_run_is_never_zero_leftovers(error, state):
    def broken(_dir):
        raise error

    sweep = WorktreeSweep(load=broken, keeps_file=Path("unused"))
    sweep.run_pass(SETTINGS, lambda: [], apply=True)
    assert sweep.section()["state"] == state
    assert sweep.section()["reason"]


def test_a_missing_copilot_folder_is_unavailable(tmp_path):
    for folder in ("", str(tmp_path)):
        with pytest.raises(SweepUnavailable):
            SweepContract.load(folder)


@pytest.mark.parametrize("stdout", ["", "not json", json.dumps({"ok": False, "error": "unreadable"})])
def test_a_helper_with_no_answer_fails_the_pass_and_holds_the_tree(tmp_path, monkeypatch, stdout):
    contract = SweepContract(tmp_path, Path("python"), env=dict)
    monkeypatch.setattr(
        contract, "_spawn", lambda *_: subprocess.CompletedProcess([], 1, stdout=stdout, stderr=""))
    with pytest.raises(SweepFailed):
        contract.scan(tmp_path, [], apply=True)
    assert "Can't tell" in contract.holder(tmp_path, [])


def test_keep_survives_a_restart_until_the_tree_changes(rig):
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    wid = _row(rig.sweep, "demo-wt-2")["id"]
    with pytest.raises(Refused):
        rig.sweep.keep(wid, "stale")
    rig.sweep.keep(wid, "m1")
    # demo-wt-1 and demo-wt-3 share the fake mark but were not kept.
    assert [r["name"] for r in rig.sweep.section()["items"]] == ["demo-wt-3"]

    restarted = rig.build()
    restarted.run_pass(SETTINGS, lambda: [], apply=False)
    assert restarted.section()["kept"] == 1
    rig.facts["now"] = Facts(branch="feat/x", files=3, unpushed=1, ahead=1, mark="m2")
    restarted.run_pass(SETTINGS, lambda: [], apply=False)
    assert restarted.section()["kept"] == 0


def test_remove_refuses_a_changed_or_held_tree_then_uses_the_helper(rig):
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    wid = _row(rig.sweep, "demo-wt-2")["id"]
    with pytest.raises(Refused, match="changed"):
        rig.sweep.remove(wid, "stale", SETTINGS, lambda: [])
    rig.contract.held = "In use: a live session"
    with pytest.raises(Refused, match="live session"):
        rig.sweep.remove(wid, "m1", SETTINGS, lambda: [])
    assert rig.contract.removed == []

    rig.contract.held = None
    rig.sweep.remove(wid, "m1", SETTINGS, lambda: [])
    assert rig.contract.removed == ["demo-wt-2"]
    assert "demo-wt-2" not in [r["name"] for r in rig.sweep.section()["items"]]


def test_lane_watch_applies_on_start_lane_end_and_issue_close():
    watch = worktree_sweep.LaneWatch()
    assert watch.observe(None, set(), 0) is False
    assert watch.observe({"a", "b"}, set(), 30) is True  # webapp start
    assert watch.observe({"a", "b"}, set(), 60) is False
    assert watch.observe(None, set(), 90) is False  # unread ends no lane
    assert watch.observe({"a"}, set(), 120) is True
    assert watch.observe({"a"}, set(), 120 + worktree_sweep.FOLLOW_UP_SECONDS) is True
    assert watch.observe({"a"}, {("demo", 2)}, 2000) is True
    assert watch.observe({"a"}, {("demo", 2)}, 2030) is False


def test_an_unarmed_instance_never_sweeps():
    runner = worktree_sweep.SweepRunner(WorktreeSweep(load=pytest.fail))
    runner.request(object(), apply=True)
    assert runner.section() == {"state": "off"}


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.test",
         "-c", "core.hooksPath=no-hooks", "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, timeout=60, creationflags=NO_WINDOW,
    )


def test_facts_count_the_work_and_move_with_it(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "a.txt").write_text("one")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "first")
    (repo / "a.txt").write_text("two!")

    first = read_facts(repo)
    assert (first.branch, first.files, first.unpushed) == ("main", 1, 1)
    # A second edit of an already-changed file is still a change.
    (repo / "a.txt").write_text("three")
    assert read_facts(repo).mark != first.mark
    # No .git of its own: unread, never an empty tree.
    assert read_facts(tmp_path) == Facts()


# A stand-in for the removal helper that refuses, in the words the real ones use.
_REFUSING = """import sys
print(f"REFUSING: {sys.argv[2]} -- it holds 1 commit not merged anywhere. Save them, then pass --force. "
      "Nothing was touched.", file=sys.stderr)
sys.exit(2)
"""


@pytest.mark.parametrize(
    "said,reason",
    [
        (
            "REFUSING: {path} is a primary checkout, not a linked worktree -- deleting it would destroy the repo's "
            "main working tree (fleet-config#589). Nothing was touched.",
            "This folder is a primary checkout, not a linked worktree.",
        ),
        (
            "Worktree NOT removed (a live process is likely holding a file inside it): {path}\n# try a sweep",
            "A live process is likely holding a file inside it.",
        ),
        (
            "rmdir of the junction did not finish within 30s; stopping",
            "Rmdir of the junction did not finish within 30s; stopping.",
        ),
        ("", ""),
    ],
)
def test_the_helpers_reason_reads_in_plain_words(tmp_path, said, reason):
    assert refusal_reason(said.format(path=tmp_path), tmp_path) == reason


def test_a_refused_removal_job_reports_the_helpers_reason(tmp_path):
    (tmp_path / "worktree_claim.py").write_text(_REFUSING, encoding="utf-8")

    class Refusing(_Contract):
        def remove(self, path):
            return SweepContract(
                tmp_path, Path(sys.executable), env=lambda: dict(os.environ)
            ).remove(path)

    contract = Refusing([_finding(tmp_path, "demo-wt-2", "has-work")])
    sweep = WorktreeSweep(load=lambda _dir: contract, facts=lambda _path: _FACTS,
                          keeps_file=tmp_path / "keeps.json")
    sweep.run_pass(SETTINGS, lambda: [], apply=False)
    wid = _row(sweep, "demo-wt-2")["id"]

    sweep.begin_removal(wid)
    with pytest.raises(Refused, match="already running"):
        sweep.begin_removal(wid)
    with pytest.raises(Refused, match="being removed"):
        sweep.keep(wid, "m1")
    assert sweep.section()["removal"]["current"] == wid

    sweep.run_removal(wid, "m1", SETTINGS, lambda: [])
    run = sweep.section()["removal"]
    assert run["state"] == "done"
    assert [(r["outcome"], r["reason"]) for r in run["results"]] == [
        ("kept", "It holds 1 commit not merged anywhere.")]
    assert (tmp_path / "demo-wt-2").is_dir()
    sweep.dismiss_removal()
    assert sweep.section()["removal"]["results"] == []


def test_a_kept_tree_outlasts_an_applying_pass_that_judges_it_finished(rig):
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    rig.sweep.keep(_row(rig.sweep, "demo-wt-2")["id"], "m1")
    rig.contract.findings[1].cls = "finished"

    rig.sweep.run_pass(SETTINGS, lambda: [], apply=True)
    assert "demo-wt-2" not in rig.contract.removed
    assert rig.sweep.section()["kept"] == 1
