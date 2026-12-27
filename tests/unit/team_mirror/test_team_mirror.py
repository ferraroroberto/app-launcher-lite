"""src.team_mirror end to end against two throwaway local repos (tests/_team_mirror_repos.py)."""

from __future__ import annotations

import dataclasses
import json
import logging
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import List

import pytest

from src.team_mirror import forge, publish, scan, snapshot, state
from src.team_mirror.links import (
    LinkError,
    MirrorLink,
    checked_link,
    parse_links,
    with_link,
)
from tests._fake_glab import FakeGlab
from tests._git_helper import GIT_HEAVY
from tests._team_mirror_repos import (
    LEAVE_OUT,
    PERSONAL_EMAIL,
    PERSONAL_NAME,
    TERM,
    WORK_EMAIL,
    WORK_NAME,
    commit_all,
    expected_files,
    files_at,
    g,
    make_world,
    write,
)

pytestmark = GIT_HEAVY


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    w = make_world(tmp_path, monkeypatch)
    link = MirrorLink("shared-app", str(w["team"]), "main", LEAVE_OUT)
    w["ctx"] = publish.Context("shared-app", w["personal"], link, scratch_root=tmp_path / "scratch",
                               state_path=tmp_path / "state.json", status_path=tmp_path / "status.json")
    return w


def test_publish_and_merge_mirrors_the_tree_as_one_work_commit(world):
    team, personal, ctx = world["team"], world["personal"], world["ctx"]
    personal_refs = g(personal, "for-each-ref", "--format=%(refname) %(objectname)")
    before = int(g(team, "rev-list", "--count", "main"))

    first = publish.publish(ctx, confirm_team_changes=True)

    assert first["result"] == "merged"
    assert files_at(team, "main") == expected_files(personal)
    assert int(g(team, "rev-list", "--count", "main")) == before + 1
    head = g(team, "log", "-1", "--format=%an|%ae|%cn|%ce", "main")
    assert head == f"{WORK_NAME}|{WORK_EMAIL}|{WORK_NAME}|{WORK_EMAIL}"
    history = g(team, "log", "--all", "--format=%an %ae %cn %ce %B")
    assert PERSONAL_NAME not in history and PERSONAL_EMAIL not in history
    assert g(personal, "for-each-ref", "--format=%(refname) %(objectname)") == personal_refs
    assert publish.status(ctx)["state"] == "up_to_date"


def test_status_counts_commits_since_the_last_publish(world):
    personal, ctx = world["personal"], world["ctx"]
    first = publish.status(ctx)
    assert first["state"] == "behind" and first["behind"] is None and not first["published_before"]
    publish.publish(ctx, confirm_team_changes=True)
    write(personal, "app/util.py", b"X = 2\n")
    commit_all(personal, "fix: bump util")
    second = publish.status(ctx)
    assert (second["state"], second["behind"], second["team_changes"]) == ("behind", 1, 0)


def test_a_second_publish_describes_only_the_new_commits(world):
    team, personal, ctx = world["team"], world["personal"], world["ctx"]
    publish.publish(ctx, confirm_team_changes=True)
    write(personal, "app/util.py", b"X = 2\n")
    commit_all(personal, "fix: bump util")
    publish.publish(ctx, confirm_team_changes=True)
    assert g(team, "log", "-1", "--format=%b", "main") == "- fix: bump util"


def test_a_request_merged_by_hand_still_bounds_the_next_description(world, monkeypatch):
    team, personal, ctx = world["team"], world["personal"], world["ctx"]
    bodies: List[str] = []

    def refuse_merge(argv, *, host=""):
        if argv[2] != "create":
            raise forge.ForgeError("gh pr merge: base branch policy prohibits the merge")
        bodies.append(argv[argv.index("--body") + 1])
        return "https://github.com/team-org/shared-app/pull/7\n"

    monkeypatch.setattr(forge, "remote_of", lambda url: forge.Remote(forge.GITHUB, "github.com", "team-org/shared-app"))
    monkeypatch.setattr(forge, "_run", refuse_merge)
    first = publish.publish(ctx, confirm_team_changes=True, now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert first["result"] == "pr_opened"
    # A squash merge on the forge: a team commit this computer never made.
    squash = g(team, "commit-tree", f"{first['branch']}^{{tree}}", "-p", "main", "-m", "Mirror update")
    g(team, "update-ref", "refs/heads/main", squash)
    write(personal, "app/util.py", b"X = 2\n")
    commit_all(personal, "fix: bump util")

    publish.publish(ctx, confirm_team_changes=True, now=datetime(2026, 1, 2, tzinfo=timezone.utc))

    assert bodies[-1] == "- fix: bump util"


def _squash_by_hand(team: Path, branch: str, *, merge: bool = False) -> str:
    """The owner merging Lite's request on the forge: a squash (or merge) commit Lite never made."""
    parents = ["-p", "main", "-p", branch] if merge else ["-p", "main"]
    sha = g(team, "commit-tree", f"{branch}^{{tree}}", *parents, "-m", "Mirror update",
            author=("Team Lead", "lead@team-host.test"))
    g(team, "update-ref", "refs/heads/main", sha)
    return sha


def _team_commit(world, rel: str, message: str) -> None:
    team, seed = world["team"], world["seed"]
    g(seed, "pull", "-q", "--no-rebase", str(team), "main")
    write(seed, rel, b"a team note\n")
    commit_all(seed, message, author=("Team Lead", "lead@team-host.test"))
    g(seed, "push", "-q", str(team), "main")


@pytest.mark.parametrize("merge", [False, True])
def test_a_request_merged_by_hand_counts_as_lites_publish(world, merge):
    team, personal, ctx = world["team"], world["personal"], world["ctx"]
    out = publish.publish(ctx, mode=publish.MODE_PR_ONLY, confirm_team_changes=True)
    _squash_by_hand(team, out["branch"], merge=merge)

    assert publish.status(ctx)["state"] == "up_to_date"
    write(personal, "app/util.py", b"X = 2\n")
    commit_all(personal, "fix: bump util")
    row = publish.status(ctx)
    assert (row["state"], row["behind"], row["team_changes"], row["published_before"]) == ("behind", 1, 0, True)
    assert publish.publish(ctx)["result"] == "merged"  # no second confirmation for Lite's own merge


def test_a_team_commit_after_a_hand_merge_is_the_only_team_change(world):
    team, personal, ctx = world["team"], world["personal"], world["ctx"]
    out = publish.publish(ctx, mode=publish.MODE_PR_ONLY, confirm_team_changes=True)
    _squash_by_hand(team, out["branch"])
    _team_commit(world, "TEAM.md", "docs: team note")
    write(personal, "app/util.py", b"X = 2\n")
    commit_all(personal, "fix: bump util")

    row = publish.status(ctx)
    assert (row["behind"], row["team_changes"]) == (1, 1)
    held = publish.publish(ctx)
    assert [c["subject"] for c in held["team_changes"]] == ["docs: team note"]


def test_a_hand_merge_sent_before_pushes_were_kept_is_still_lites(world):
    team, personal, ctx = world["team"], world["personal"], world["ctx"]
    out = publish.publish(ctx, mode=publish.MODE_PR_ONLY, confirm_team_changes=True)
    saved = json.loads(ctx.state_path.read_text(encoding="utf-8"))
    saved["shared-app"].pop("pushes", None)  # a state file written before the pushes were kept
    ctx.state_path.write_text(json.dumps(saved), encoding="utf-8")
    _squash_by_hand(team, out["branch"])
    write(personal, "app/util.py", b"X = 2\n")
    commit_all(personal, "fix: bump util")

    row = publish.status(ctx)
    assert (row["behind"], row["team_changes"]) == (1, 0)


@pytest.mark.parametrize("merge", ["open", "by_hand", "by_hand_after_a_team_commit"])
def test_the_preview_count_starts_where_its_description_does(world, merge):
    team, personal, seed, ctx = world["team"], world["personal"], world["seed"], world["ctx"]
    out = publish.publish(ctx, mode=publish.MODE_PR_ONLY, confirm_team_changes=True)
    if merge == "by_hand":
        _squash_by_hand(team, out["branch"])
    elif merge == "by_hand_after_a_team_commit":
        # The squash's tree is neither side's, so Lite cannot tell it is its own request.
        _team_commit(world, "TEAM.md", "docs: team note")
        g(seed, "fetch", "-q", str(team), out["branch"])
        g(seed, "merge", "-q", "--squash", "FETCH_HEAD")
        g(seed, "commit", "-q", "-m", "Mirror update")
        g(seed, "push", "-q", str(team), "main")
    write(personal, "app/util.py", b"X = 2\n")
    commit_all(personal, "fix: bump util")

    shown = publish.preview(ctx)

    assert (shown["new_commits"], shown["pr_body"]) == (1, "- fix: bump util")
    # The row's count still starts at a publish Lite saw merge.
    assert publish.status(ctx)["behind"] == (1 if merge == "by_hand" else None)


def test_no_usable_previous_point_is_one_line_not_the_history(world):
    personal, ctx = world["personal"], world["ctx"]
    never = publish.preview(ctx)
    assert (never["new_commits"], never["publish_recorded"]) == (None, False)
    assert never["pr_body"] == "No earlier publish is recorded on this computer, so no commits are listed."
    publish.publish(ctx, confirm_team_changes=True)
    write(personal, "app/util.py", b"X = 2\n")
    g(personal, "add", "-A")
    g(personal, "commit", "-q", "--amend", "-m", "feat: add util, reworded")  # the published commit is gone
    lost = publish.preview(ctx)
    assert (lost["new_commits"], lost["publish_recorded"]) == (None, True)
    assert lost["pr_body"] == (
        "Previous publish point unknown: it was not found in the app's main history, so no commits are listed.")


def test_a_leave_out_only_change_is_up_to_date(world):
    personal, ctx = world["personal"], world["ctx"]
    publish.publish(ctx, confirm_team_changes=True)
    write(personal, "private/notes.md", b"still only for me\n")
    commit_all(personal, "chore: notes")
    assert publish.status(ctx)["state"] == "up_to_date"
    assert publish.publish(ctx)["result"] == "up_to_date"


def test_a_privacy_match_blocks_and_names_file_and_line(world):
    personal, team, ctx = world["personal"], world["team"], world["ctx"]
    write(personal, "docs/guide.md", f"one\ntwo\nsee {TERM} here\n".encode())
    commit_all(personal, "docs: guide")
    before = g(team, "rev-parse", "main")

    out = publish.publish(ctx, confirm_team_changes=True)

    assert out["result"] == "blocked"
    [found] = out["scan"]["findings"]
    assert (found["path"], found["line"], found["rule"]) == ("docs/guide.md", 3, "term-app")
    assert (found["before"], found["match"], found["after"]) == ("see ", TERM, " here")
    assert g(team, "rev-parse", "main") == before
    shown = publish.preview(ctx)
    assert shown["scan"]["state"] == "blocked" and not shown["can_publish"]


def test_publish_anyway_goes_through_and_the_matched_text_stays_in_the_sheet(world, monkeypatch, caplog):
    personal, team = world["personal"], world["team"]
    ctx = dataclasses.replace(world["ctx"], hub_url="http://hub.test")
    # An earlier publish point, so the PR text has a commit subject to send.
    state.record_sent("shared-app", g(personal, "rev-parse", "HEAD"), ctx.state_path)
    write(personal, "docs/guide.md", f"the {TERM} fixture\n".encode())
    commit_all(personal, "docs: guide")
    sent: List[str] = []  # everything handed to the hub and to the git host
    monkeypatch.setattr(publish.llm_client, "summarize",
                        lambda url, text, prompt, **kw: sent.append(f"{prompt} {text}") or "Drafted.")
    monkeypatch.setattr(forge, "remote_of", lambda url: forge.Remote(forge.GITHUB, "github.com", "team-org/shared-app"))
    monkeypatch.setattr(forge, "_run", lambda argv, *, host="": sent.append(" ".join(argv))
                        or "https://github.com/team-org/shared-app/pull/7\n")
    caplog.set_level(logging.DEBUG)

    review = publish.preview(ctx)["scan"]["review"]
    off = publish.publish(ctx, mode=publish.MODE_PR_ONLY, confirm_team_changes=True)
    assert off["result"] == "blocked" and "overrides" not in state.last_publish("shared-app", ctx.state_path)
    out = publish.publish(ctx, mode=publish.MODE_PR_ONLY, confirm_team_changes=True, publish_anyway=review)

    assert out["result"] == "pr_opened"
    [entry] = json.loads(ctx.state_path.read_text(encoding="utf-8"))["shared-app"]["overrides"]
    assert entry["findings"] == 1 and entry["at"] and entry["commit"] == g(team, "rev-parse", out["branch"])
    assert not publish.status(ctx)["published_before"]
    message = g(team, "log", "-1", "--format=%B", out["branch"])
    assert any("pr create" in s for s in sent) and any("docs: guide" in s for s in sent)
    for text in (*sent, message, caplog.text, ctx.state_path.read_text(encoding="utf-8")):
        assert TERM not in text and "fixture" not in text
    assert "overr" not in message.lower() and "finding" not in message.lower()

    # A later recorded publish keeps the override beside it.
    assert publish.publish(ctx, confirm_team_changes=True, publish_anyway=review)["result"] == "merged"
    saved = json.loads(ctx.state_path.read_text(encoding="utf-8"))["shared-app"]
    assert len(saved["overrides"]) == 2 and saved["published_at"]


def test_an_override_covers_only_the_reviewed_file_findings(world):
    personal, team, ctx = world["personal"], world["team"], world["ctx"]
    write(personal, "docs/guide.md", f"see {TERM}\n".encode())
    commit_all(personal, "docs: guide")
    reviewed = publish.preview(ctx)["scan"]["review"]
    before = g(team, "rev-parse", "main")

    write(personal, "docs/more.md", f"and {TERM}\n".encode())
    commit_all(personal, "docs: more")
    held = publish.publish(ctx, confirm_team_changes=True, publish_anyway=reviewed)
    assert held["result"] == "blocked" and held["stale_review"] and len(held["scan"]["findings"]) == 2

    current = held["scan"]["review"]
    out = publish.publish(ctx, confirm_team_changes=True, publish_anyway=current, pr_body=f"about {TERM}")
    assert out["result"] == "blocked" and False in [f["in_file"] for f in out["scan"]["findings"]]

    # A rule that could not run blocks even beside findings the owner reviewed.
    g(personal, "update-index", "--add", "--cacheinfo", f"160000,{g(personal, 'rev-parse', 'HEAD')},vendor/lib")
    g(personal, "commit", "-q", "-m", "chore: add a submodule")
    out = publish.publish(ctx, confirm_team_changes=True, publish_anyway=current)
    assert out["result"] == "blocked" and out["scan"]["unknown"] and out["scan"]["findings"]
    assert out["scan"]["review"] == ""
    assert g(team, "rev-parse", "main") == before


def test_each_rules_match_is_marked_in_its_trimmed_line(world):
    # Joined at run time, so no personal-data shape sits in this file.
    home, mail = "/" + "home/vexmoor", "vex@" + "brask-corp.io"
    files = {
        "path.md": f"cd {home}/app",
        "mail.md": "git@" + f"host.io:o/r then {mail}",
        "run.sh": "OWNER=qbrask",
        "long.md": "x " * 200 + f"{TERM} " + "y " * 200,
        "mark.md": f"{TERM} <!-- term-app-exempt -->",
    }

    result = scan.scan([(name, text.encode()) for name, text in files.items()], world["personal"], ())

    found = {(f.path, f.rule): f for f in result.findings}
    assert found["path.md", "user-path"].match == home
    assert found["mail.md", "personal-email"].match == mail
    assert found["run.sh", "handle-default"].match == "qbrask"
    assert found["mark.md", "bare-exempt"].match.startswith("term-app-exempt")
    cut = found["long.md", "term-app"]
    assert cut.match == TERM and cut.before.startswith("…") and cut.after.endswith("…")
    assert len(cut.before + cut.match + cut.after) == scan.EXCERPT_CHARS + 2
    assert TERM not in repr(result)


@pytest.mark.parametrize("content", [None, "apps = [unclosed"])
def test_no_usable_term_list_is_one_blocking_line_with_its_fix(world, monkeypatch, content):
    home = world["tmp"] / "home"
    default = home / ".config" / "personal-data" / "terms.toml"
    if content is not None:
        default.parent.mkdir(parents=True)
        default.write_text(content, encoding="utf-8")
    monkeypatch.delenv("PERSONAL_DATA_TERMS")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    out = publish.preview(world["ctx"])

    assert out["scan"]["state"] == "unknown" and not out["can_publish"]
    assert list(out["scan"]["unknown"]) == ["term-list"]
    line = out["scan"]["unknown"]["term-list"]
    assert "~/.config/personal-data/terms.toml" in line and "nothing is published" in line
    assert ("Create it" if content is None else "Fix that file") in line
    assert out["scan"]["review"] == ""
    assert publish.publish(world["ctx"], confirm_team_changes=True, publish_anyway="any")["result"] == "blocked"


def test_the_settings_path_is_the_list_the_scan_reads(world):
    mine = world["tmp"] / "my-terms.toml"
    mine.write_text('names = ["Vexmoor"]\nhandles = ["nobody-here"]\nemails = []\ndomains = []\napps = []\n',
                    encoding="utf-8")
    write(world["personal"], "docs/guide.md", b"ask Vexmoor\n")
    commit_all(world["personal"], "docs: guide")

    out = publish.preview(dataclasses.replace(world["ctx"], term_list=str(mine)))
    assert [(f["rule"], f["match"]) for f in out["scan"]["findings"]] == [("term-name", "Vexmoor")]

    # The default list (here the env var's) still applies with the setting empty.
    assert publish.preview(world["ctx"])["scan"]["state"] == "clear"

    gone = str(world["tmp"] / "gone.toml")
    out = publish.preview(dataclasses.replace(world["ctx"], term_list=gone))
    assert out["scan"]["state"] == "unknown" and not out["can_publish"]
    assert gone in out["scan"]["unknown"]["term-list"]


def test_a_preview_logs_each_phase_and_scans_while_the_text_is_drafted(world, monkeypatch, caplog):
    scanning = threading.Event()
    steps: List[str] = []
    real_read = snapshot.read_files

    def read(repo, files):
        steps.append(publish.preview_step("shared-app"))
        scanning.set()
        return real_read(repo, files)

    def draft(ctx, subjects, empty_text):
        # Only true when the scan runs without waiting for this call to return.
        assert scanning.wait(timeout=30)
        return "Drafted.", "hub"

    monkeypatch.setattr(snapshot, "read_files", read)
    monkeypatch.setattr(publish, "draft_pr_text", draft)
    # A one-byte batch: every file is its own cat-file read, and none may be lost.
    monkeypatch.setattr(snapshot, "BLOB_BATCH_BYTES", 1)

    with caplog.at_level(logging.INFO, logger="src.team_mirror.publish"):
        out = publish.preview(world["ctx"])

    assert out["pr_body"] == "Drafted." and out["scan"]["state"] == "clear"
    assert out["scan"]["scanned"] == len(expected_files(world["personal"])) - 1 + 2  # not the binary; title, text
    assert steps == [f"Privacy scan of {len(expected_files(world['personal']))} files"]
    assert publish.preview_step("shared-app") == ""
    log = caplog.text
    for phase in ("fetching the app's main", "fetching the team main", "building the tree", "drafting the PR text",
                  "privacy scan of 4 files", "listing the changes", "ended after"):
        assert phase in log

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="src.team_mirror.publish"):
        publish.status(world["ctx"])
    assert [r.getMessage().split(" after ")[0] for r in caplog.records] == [
        "ℹ️ team mirror: check shared-app: behind"]


def test_a_status_row_builds_no_tree_scans_nothing_and_agrees_with_the_tree(world, monkeypatch):
    personal, ctx = world["personal"], world["ctx"]
    publish.publish(ctx, confirm_team_changes=True)
    # A link edit alone must show: the team still holds what is now left out, or lacks what no longer is.
    links = [dataclasses.replace(ctx.link, leave_out=paths) for paths in
             (LEAVE_OUT, (*LEAVE_OUT, "app/util.py"), ("local.cfg",), (*LEAVE_OUT, "*.bin"), ())]
    repo = snapshot.scratch_repo("shared-app", ctx.scratch_root)
    team_tree = g(world["team"], "rev-parse", "main^{tree}")
    built = [snapshot.build_tree(repo, g(personal, "rev-parse", "main"), l.leave_out) == team_tree for l in links]

    for name in ("build_tree", "tree_files", "read_files"):
        monkeypatch.setattr(snapshot, name, lambda *a, **k: pytest.fail("a status row built or read the tree"))
    monkeypatch.setattr(publish.scan, "scan", lambda *a, **k: pytest.fail("a status row ran the privacy scan"))

    states = [publish.status(dataclasses.replace(ctx, link=l))["state"] for l in links]
    assert states == ["up_to_date" if same else "behind" for same in built]
    assert built == [True, False, False, False, False]


def test_the_saved_row_outlives_the_process_until_it_is_due_or_the_link_changes(world, monkeypatch):
    ctx = world["ctx"]
    assert publish.last_row(ctx) == {"project": "shared-app", "state": "unchecked", "stale": True}
    first = publish.cached_status(ctx)

    # Only the file is left to answer from, as after a restart: no git may run.
    with monkeypatch.context() as no_git:
        no_git.setattr(snapshot, "run_git_proc", lambda *a, **k: pytest.fail("the saved row ran git"))
        assert publish.last_row(ctx) == first == publish.cached_status(ctx)
        other = dataclasses.replace(ctx, link=dataclasses.replace(ctx.link, branch="release"))
        assert publish.last_row(other)["state"] == "unchecked"
    saved = json.loads(ctx.status_path.read_text(encoding="utf-8"))
    assert str(world["team"]) not in json.dumps(saved) and TERM not in json.dumps(saved)

    saved["shared-app"]["row"]["checked_at"] = "2020-01-01T00:00:00Z"
    ctx.status_path.write_text(json.dumps(saved), encoding="utf-8")
    assert publish.last_row(ctx)["stale"] and publish.last_row(ctx)["checked_at"] == "2020-01-01T00:00:00Z"
    assert publish.cached_status(ctx)["checked_at"] > "2020-01-01T00:00:00Z"

    publish.publish(ctx, confirm_team_changes=True)
    assert publish.last_row(ctx)["state"] == "unchecked"


def test_a_submodule_entry_is_unknown_never_clear(world):
    head = g(world["personal"], "rev-parse", "HEAD")
    g(world["personal"], "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib")
    g(world["personal"], "commit", "-q", "-m", "chore: add a submodule")

    out = publish.preview(world["ctx"])

    assert out["scan"]["state"] == "unknown" and "vendor/lib" in out["scan"]["unknown"]


def test_a_team_side_commit_needs_a_second_confirmation(world):
    team, seed, personal, ctx = world["team"], world["seed"], world["personal"], world["ctx"]
    publish.publish(ctx, confirm_team_changes=True)
    g(seed, "pull", "-q", str(team), "main")
    write(seed, "TEAM.md", b"a team note\n")
    commit_all(seed, "docs: team note", author=("Team Lead", "lead@team-host.test"))
    g(seed, "push", "-q", str(team), "main")
    write(personal, "app/util.py", b"X = 3\n")
    commit_all(personal, "fix: util again")

    held = publish.publish(ctx)
    assert held["result"] == "needs_confirmation"
    assert [c["subject"] for c in held["team_changes"]] == ["docs: team note"]

    assert publish.publish(ctx, confirm_team_changes=True)["result"] == "merged"
    assert files_at(team, "main") == expected_files(personal)


def test_first_publish_onto_a_seeded_team_repo_asks_first(world):
    out = publish.publish(world["ctx"])
    assert out["result"] == "needs_confirmation"
    assert [c["subject"] for c in out["team_changes"]] == ["Initial commit"]


def test_a_refused_merge_stops_at_an_open_pr(world, monkeypatch):
    team, ctx = world["team"], world["ctx"]
    before = g(team, "rev-parse", "main")
    calls: List[List[str]] = []

    def fake_run(argv, *, host=""):
        calls.append(list(argv))
        if argv[2] == "create":
            return "https://github.com/team-org/shared-app/pull/7\n"
        raise forge.ForgeError("gh pr merge: base branch policy prohibits the merge")

    monkeypatch.setattr(forge, "remote_of", lambda url: forge.Remote(forge.GITHUB, "github.com", "team-org/shared-app"))
    monkeypatch.setattr(forge, "_run", fake_run)

    out = publish.publish(ctx, confirm_team_changes=True)

    assert out["result"] == "pr_opened"
    assert out["url"] == "https://github.com/team-org/shared-app/pull/7"
    assert "did not allow merging" in out["note"]
    assert g(team, "rev-parse", "main") == before
    assert g(team, "rev-parse", "--verify", f"refs/heads/{out['branch']}")
    assert [c[:3] for c in calls] == [["gh", "pr", "create"], ["gh", "pr", "merge"]]


@pytest.mark.parametrize(("merge_code", "view", "expected"), [
    (0, (0, '{"state": "opened"}', ""), "merge_queued"),
    (0, (0, '{"state": "merged"}', ""), "merged"),
    (1, (0, '{"state": "merged"}', ""), "merged"),
    (1, (0, '{"state": "opened"}', ""), "pr_opened"),
    (0, (0, '{"state": "locked"}', ""), "merge_unconfirmed"),
    (0, (0, "not json", ""), "merge_unconfirmed"),
    (0, (1, "", "404 Not Found"), "merge_unconfirmed"),
])
def test_a_gitlab_publish_is_recorded_only_when_the_request_reads_merged(world, monkeypatch, merge_code,
                                                                         view, expected):
    ctx = world["ctx"]
    mr = "https://gitlab.team.test/grp/app/-/merge_requests/7"
    remote = forge.remote_of("https://gitlab.team.test/grp/app.git")
    monkeypatch.setattr(forge, "remote_of", lambda url: remote)

    def answer(args):
        if args[:2] == ["mr", "view"]:
            assert args[2:5] == ["7", "--repo", remote.web_url]
            return view
        if args[:2] == ["mr", "merge"]:
            return merge_code, "", "405 Method Not Allowed" if merge_code else ""
        return 0, f"{mr}\n", ""

    FakeGlab(monkeypatch, answer)
    out = publish.publish(ctx, confirm_team_changes=True)

    assert (out["result"], out["url"]) == (expected, mr)
    saved = state.last_publish("shared-app", ctx.state_path)
    assert ("published_at" in saved) is (expected == "merged") and saved["sent_sha"]


def test_open_pr_only_on_a_local_team_repo_pushes_the_branch(world):
    team, ctx = world["team"], world["ctx"]
    before = g(team, "rev-parse", "main")
    moment = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    out = publish.publish(ctx, mode=publish.MODE_PR_ONLY, confirm_team_changes=True, now=moment)
    assert out["result"] == "branch_pushed"
    assert g(team, "rev-parse", "main") == before
    assert files_at(team, out["branch"]) == expected_files(world["personal"])

    # A second publish within the same second gets its own branch and leaves the first one as it was.
    again = publish.publish(ctx, mode=publish.MODE_PR_ONLY, confirm_team_changes=True, now=moment,
                            pr_body="another description")
    assert again["result"] == "branch_pushed" and again["branch"] != out["branch"]
    assert [g(team, "rev-parse", p["branch"]) for p in (out, again)] == [out["commit"], again["commit"]]


def test_preview_lists_changes_and_the_drafted_text(world):
    out = publish.preview(world["ctx"])
    changes = {c["path"]: c["status"] for c in out["changes"]}
    assert changes["app/util.py"] == "A" and changes["README.md"] == "M"
    assert "private/notes.md" not in changes and "local.cfg" not in changes
    assert out["pr_body_source"] == "subjects" and out["pr_body"]
    assert out["scan"]["state"] == "clear" and out["can_publish"] and out["needs_confirmation"]
    assert out["identity"] == {"name": WORK_NAME, "email": WORK_EMAIL}
    assert out["left_out"] == list(LEAVE_OUT)


def test_an_identity_read_that_times_out_is_not_reported_as_unset(world, monkeypatch, caplog):
    real = subprocess.run

    def slow(cmd, **kwargs):
        if "--global" in cmd:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return real(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", slow)
    caplog.set_level(logging.INFO, "src.team_mirror.links")
    message = "could not read git identity: timed out"
    assert publish.publish(world["ctx"], confirm_team_changes=True) == {"result": "identity_unknown", "error": message}
    seen = publish.preview(world["ctx"])
    assert (seen["identity"], seen["identity_error"], seen["can_publish"]) == (None, message, False)
    assert message in caplog.text


def test_an_identity_that_is_not_set_still_says_so(world, monkeypatch):
    empty = world["tmp"] / "empty-gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    assert publish.publish(world["ctx"], confirm_team_changes=True)["result"] == "no_identity"
    assert publish.preview(world["ctx"])["identity_error"] == ""


def test_check_access_names_each_problem(world):
    repo = snapshot.scratch_repo("probe", world["tmp"] / "scratch")
    assert snapshot.check_access(repo, str(world["team"]), "main") is None
    assert "no branch named release" in snapshot.check_access(repo, str(world["team"]), "release")
    missing = snapshot.check_access(repo, str(world["tmp"] / "nowhere.git"), "main")
    assert missing.startswith("no repository at that URL")


@pytest.mark.parametrize("stderr, starts", [
    ("fatal: '/tmp/run403/nowhere.git' does not appear to be a git repository", "no repository at that URL"),
    ("fatal: repository 'https://host.test/team/app403.git/' not found", "no repository at that URL"),
    ("fatal: unable to access 'https://host.test/team/app.git/': The requested URL returned error: 403",
     "the sign-in was refused"),
    ("error: RPC failed; HTTP 403 curl 22", "the sign-in was refused"),
])
def test_access_problem_reads_403_as_a_status_not_as_digits_in_the_url(stderr, starts):
    assert snapshot.access_problem(stderr).startswith(starts)


def test_forge_is_chosen_from_the_url_host():
    assert forge.remote_of("https://github.com/team-org/app.git") == forge.Remote(forge.GITHUB, "github.com", "team-org/app")
    assert forge.remote_of("git@gitlab.team.test:grp/sub/app.git") == forge.Remote(forge.GITLAB, "gitlab.team.test", "grp/sub/app")
    assert forge.remote_of("file:///srv/team.git").kind == forge.LOCAL
    assert forge.remote_of("/srv/team.git").kind == forge.LOCAL


@pytest.mark.parametrize("row, field", [
    ({"project": "", "team_url": "https://github.com/o/r"}, "project"),
    ({"project": "a/b", "team_url": "https://github.com/o/r"}, "project"),
    ({"project": "app", "team_url": "not a url"}, "team_url"),
    ({"project": "app", "team_url": "https://github.com/o/r", "branch": "bad..name"}, "branch"),
    ({"project": "app", "team_url": "https://github.com/o/r", "leave_out": ["../up"]}, "leave_out"),
])
def test_checked_link_refuses_with_the_field(row, field):
    with pytest.raises(LinkError) as caught:
        checked_link(row)
    assert caught.value.field == field


def test_parse_links_drops_a_bad_row_only():
    links = parse_links([{"project": "app", "team_url": "https://github.com/o/r", "leave_out": ["a\\b/"]},
                         {"project": "", "team_url": "x"}, "junk"])
    assert list(links) == ["app"] and links["app"].leave_out == ("a/b", "LICENSE") and links["app"].branch == "main"


def test_license_is_left_out_by_default_and_a_removal_is_kept():
    row = {"project": "app", "team_url": "https://github.com/o/r"}
    # A row saved before the default existed: its own paths first and unchanged.
    assert parse_links([{**row, "leave_out": ["z", "a"]}])["app"].leave_out == ("z", "a", "LICENSE")
    assert parse_links([{**row, "leave_out": ["LICENSE", "a"]}])["app"].leave_out == ("LICENSE", "a")
    assert parse_links([row])["app"].leave_out == ("LICENSE",)
    # The Link sheet's list is the owner's own, and stays so through save and reload.
    removed = checked_link({**row, "leave_out": ["a"]})
    assert removed.leave_out == ("a",)
    assert parse_links(with_link([], removed))["app"].leave_out == ("a",)
    assert parse_links(with_link([], checked_link({**row, "leave_out": []})))["app"].leave_out == ()
    # Saving another link writes the default into the rows it carries along.
    other = checked_link({"project": "zed", "team_url": row["team_url"], "leave_out": []})
    assert with_link([{**row, "leave_out": ["a"]}], other)[0]["leave_out"] == ["a", "LICENSE"]


def test_a_left_out_license_is_neither_published_nor_scanned(world):
    personal, team = world["personal"], world["team"]
    write(personal, "LICENSE", f"Copyright {TERM}\n".encode())
    commit_all(personal, "docs: licence")
    [link] = parse_links([{**world["ctx"].link.as_row(), "leave_out": list(LEAVE_OUT), "leave_out_set": False}]).values()

    out = publish.publish(dataclasses.replace(world["ctx"], link=link), confirm_team_changes=True)

    # The listed term sits only in LICENSE, so a scan that was given it would have blocked.
    assert out["result"] == "merged"
    assert "LICENSE" not in files_at(team, "main")
    kept = dataclasses.replace(link, leave_out=LEAVE_OUT)
    assert publish.publish(dataclasses.replace(world["ctx"], link=kept))["result"] == "blocked"
