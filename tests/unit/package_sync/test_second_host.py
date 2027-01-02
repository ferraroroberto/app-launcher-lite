"""The package releases on a second git host: each state the check can find, and a publish to a fake remote.

Both hosts are local bare repos, the registry is a JSON file, and the checkout's publisher is a
stand-in that prints the real one's ``PUBLISH=`` lines and writes to that file.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.clients import gitlab_packages, glab_cli
from src.package_sync import second_host, second_host_publish
from src.package_sync.pins import PACKAGES
from src.package_sync.repos import PinnedRepo
from src.package_sync.second_host import TagRef, Target, releases
from src.progress.step_tracker import StepProgress, plan_item
from tests._git_helper import GIT_HEAVY, git
from tests._package_sync_repos import isolate_git

pytestmark = GIT_HEAVY
_REAL_FILE_DIGESTS = gitlab_packages.file_digests
_REAL_PACKAGE_IDS = gitlab_packages.package_ids

WHEEL, SDIST = "a" * 64, "b" * 64
_PUBLISHER = '''
import json, pathlib, sys
here = pathlib.Path(__file__).resolve().parents[2]
argv = sys.argv[1:]
with (here.parent / "calls.txt").open("a") as fh:
    fh.write(("dry " if "--dry-run" in argv else "real ") + argv[argv.index("--package") + 1] + "\\n")
ver = (pathlib.Path(argv[argv.index("--candidate") + 1]) / "VERSION").read_text().strip()
line = f"channel={argv[argv.index('--remote') + 1]} version={ver}"
mode = (here.parent / "mode.txt").read_text()
if mode == "mismatch":
    print("PUBLISH=failed a build of the tag does not match the digests the tag records")
    sys.exit(1)
if "--dry-run" in argv:
    print(f"PUBLISH=dry-run {line} nothing written")
elif mode == "refused":
    print(f"PUBLISH=failed {line} the registry refused the upload")
    sys.exit(1)
elif mode == "lost":
    print(f"PUBLISH=published {line} 2 file(s) with the recorded size and SHA-256")
elif mode == "unconfirmed":
    print(f"PUBLISH=unknown {line} the host does not report the files")
    sys.exit(3)
elif ver in (held := json.loads((here.parent / "registry.json").read_text())):
    print(f"PUBLISH=unknown {line} the host refused a version it already has")
    sys.exit(3)
else:
    held[ver] = [None, None] if mode == "bare" else ["%s", "%s"]
    (here.parent / "registry.json").write_text(json.dumps(held))
    print(f"PUBLISH=published {line} 2 file(s) with the recorded size and SHA-256")
''' % (WHEEL, SDIST)


def _release(repo: Path, ver: str, *, record: bool = True) -> None:
    (repo / "VERSION").write_text(ver + "\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", ver)
    lines = f"commit={git(repo, 'rev-parse', 'HEAD')}\nwheel_sha256={WHEEL}\nsdist_sha256={SDIST}\n" if record else "notes\n"
    git(repo, "tag", "-a", f"ratchets-v{ver}", "-m", lines)


@pytest.fixture
def hosts(tmp_path, monkeypatch):
    """A checkout with one release, pushed to ``origin`` in full and to ``second`` without its tag."""
    isolate_git(tmp_path, monkeypatch)
    for name in ("origin", "second"):
        git(tmp_path, "init", "-q", "--bare", "-b", "main", str(tmp_path / f"{name}.git"))
    repo = tmp_path / "source"
    (repo / "scripts" / "tools").mkdir(parents=True)
    (repo / "scripts" / "tools" / "ratchets_release.py").write_text(_PUBLISHER, encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    _release(repo, "1.0.0")
    for name in ("origin", "second"):
        git(repo, "remote", "add", name, str(tmp_path / f"{name}.git"))
        git(repo, "push", "-q", name, "main")
    git(repo, "push", "-q", "origin", "ratchets-v1.0.0")
    registry = tmp_path / "registry.json"
    registry.write_text("{}", encoding="utf-8")
    (tmp_path / "mode.txt").write_text("ok", encoding="utf-8")
    monkeypatch.setattr(second_host.forge, "source_of", lambda url, host="": "gitlab")
    monkeypatch.setattr(second_host.gitlab_packages, "package_ids",
                        lambda project, package, host: {v: [n] for n, v in enumerate(json.loads(registry.read_text()))})
    monkeypatch.setattr(second_host.gitlab_packages, "file_digests",
                        lambda project, ids, host: set(list(json.loads(registry.read_text()).values())[ids[0]]))
    monkeypatch.setattr(second_host_publish, "venv_python", lambda root: Path(sys.executable))
    return tmp_path, Target(repo, "origin", "second")


def _state(target: Target) -> str:
    (release,) = releases(target, [], "")
    return release.state


def _publish(target: Target) -> dict:
    progress = StepProgress()
    progress.begin()
    second_host_publish.publish(target, [], "", progress)
    snap = progress.snapshot()
    assert snap is not None and snap["state"] == "done"
    return snap


def _second_tag(root: Path) -> str:
    return git(root / "second.git", "tag", "-l")


def test_the_check_tells_a_missing_tag_missing_files_and_in_sync_apart(hosts):
    root, target = hosts
    assert _state(target) == "missing-tag"
    git(target.checkout, "push", "-q", "second", "ratchets-v1.0.0")
    assert _state(target) == "missing-files"
    (root / "registry.json").write_text(json.dumps({"1.0.0": [WHEEL, "c" * 64]}), encoding="utf-8")
    assert _state(target) == "missing-files", "a file with other bytes is not the release's file"
    (root / "registry.json").write_text(json.dumps({"1.0.0": [WHEEL, SDIST]}), encoding="utf-8")
    assert _state(target) == "in-sync"


def test_what_cannot_be_established_is_unknown_with_its_reason(hosts, monkeypatch):
    root, target = hosts
    git(target.checkout, "push", "-q", "second", "ratchets-v1.0.0")

    def refuse(*args):
        raise glab_cli.GlabError("glab api: not signed in")

    monkeypatch.setattr(second_host.gitlab_packages, "package_ids", refuse)
    (release,) = releases(target, [], "")
    assert release.state == "unknown" and "not signed in" in release.why
    _release(target.checkout, "1.1.0", record=False)
    for name in ("origin", "second"):
        git(target.checkout, "push", "-q", name, "ratchets-v1.1.0")
    (release,) = releases(target, [], "")
    assert (release.version, release.state) == ("1.1.0", "unknown") and "no file digests" in release.why


def test_a_host_that_does_not_answer_is_an_error_never_in_sync(hosts):
    root, target = hosts
    (root / "second.git").rename(root / "gone.git")
    body = second_host.check(target, [], "")
    assert "reading the tags on second" in body["error"] and not body["releases"]


def test_a_check_reads_a_tag_this_checkout_lacks_without_writing_a_ref(hosts):
    root, target = hosts
    git(target.checkout, "push", "-q", "second", "ratchets-v1.0.0")
    clone = root / "clone"
    git(root, "clone", "-q", "--no-tags", str(root / "origin.git"), str(clone))
    git(clone, "remote", "add", "second", str(root / "second.git"))
    assert _state(Target(clone, "origin", "second")) == "missing-files"
    assert git(clone, "tag", "-l") == ""


def test_publish_pushes_the_missing_tag_then_runs_the_publisher_dry_first(hosts):
    root, target = hosts
    (result,) = _publish(target)["results"]
    assert result["state"] == "published" and result["detail"].startswith("the tag was pushed; 2 file(s)")
    assert _second_tag(root) == "ratchets-v1.0.0"
    assert (root / "calls.txt").read_text().split("\n")[:2] == ["dry ratchets", "real ratchets"]
    assert _state(target) == "in-sync"
    assert len(git(target.checkout, "worktree", "list").splitlines()) == 1
    assert _publish(target)["results"] == [], "a second publish finds nothing to send"


def _steps(snap: dict) -> list:
    (item,) = snap["items"]
    return [(step["key"], step["state"]) for step in item["steps"]]


def test_a_publish_keeps_each_step_with_its_times(hosts):
    root, target = hosts
    snap = _publish(target)
    assert [step["label"] for step in snap["items"][0]["steps"]] == [
        "Push the tag", "Dry run", "Build and upload", "Read the digests back"]
    assert snap["items"][0]["name"] == "fleet-ratchets 1.0.0"
    assert {state for _, state in _steps(snap)} == {"done"}
    assert all(step["started_at"] <= step["finished_at"] for step in snap["items"][0]["steps"])


@pytest.mark.parametrize("mode, states, at, reason", [
    ("mismatch", ["done", "failed", "not-run", "not-run"], 1, "does not match the digests"),
    ("refused", ["done", "done", "failed", "not-run"], 2, "the registry refused the upload"),
    ("unconfirmed", ["done", "done", "unknown", "unknown"], 2, "does not report the files"),
    ("lost", ["done", "done", "done", "unknown"], 3, "now reads missing-files")])
def test_a_step_that_fails_in_the_middle_says_why_and_the_later_ones_did_not_run(hosts, mode, states, at, reason):
    root, target = hosts
    (root / "mode.txt").write_text(mode, encoding="utf-8")
    snap = _publish(target)
    assert [state for _, state in _steps(snap)] == states
    assert reason in snap["items"][0]["steps"][at]["reason"]
    assert snap["results"][0]["state"] == ("failed" if "failed" in states else "unknown")
    never = [step for step in snap["items"][0]["steps"] if step["state"] == "not-run"]
    assert all(step["started_at"] is None for step in never)


def test_a_run_that_stops_leaves_no_step_running():
    progress = StepProgress()
    progress.begin()
    progress.planned([plan_item("a", "a 1", [("one", "One"), ("two", "Two")])])
    progress.mark("a", "one", "running")
    first = progress.snapshot()
    progress.finish("the disk is full")
    assert first is not None and _steps(first) == [("one", "running"), ("two", "waiting")], "a reader holds a copy"
    assert _steps(progress.snapshot()) == [("one", "unknown"), ("two", "not-run")]
    assert progress.snapshot()["items"][0]["steps"][0]["reason"] == "the disk is full"


def test_the_same_step_said_again_keeps_its_start():
    progress = StepProgress()
    progress.begin()
    progress.started("a", "Dry run")
    progress._state["step_at"] = "earlier"  # type: ignore[index]
    progress.started("a", "Dry run")
    assert progress.snapshot()["step_at"] == "earlier"
    progress.started("a")
    assert "step" not in progress.snapshot() and "step_at" not in progress.snapshot()


def test_a_tag_at_another_commit_is_refused_and_not_moved(hosts):
    root, target = hosts
    elsewhere = git(target.checkout, "commit-tree", "HEAD^{tree}", "-m", "other")
    git(target.checkout, "push", "-q", "second", f"{elsewhere}:refs/tags/ratchets-v1.0.0")
    assert _state(target) == "different-commit"
    (result,) = _publish(target)["results"]
    assert result["state"] == "skipped" and "another commit" in result["detail"] and "never moves" in result["detail"]
    assert git(root / "second.git", "rev-parse", "ratchets-v1.0.0") == elsewhere
    assert not (root / "calls.txt").exists()


@pytest.mark.parametrize("mode, state, calls", [("mismatch", "failed", 1), ("unconfirmed", "unknown", 2)])
def test_a_publisher_that_does_not_confirm_is_never_published(hosts, mode, state, calls):
    root, target = hosts
    (root / "mode.txt").write_text(mode, encoding="utf-8")
    (result,) = _publish(target)["results"]
    assert result["state"] == state
    assert len((root / "calls.txt").read_text().splitlines()) == calls


def _as_git_2_18(monkeypatch):
    """Refuse what git 2.18 refuses, in its own words; every other command runs on this computer's git."""
    real = second_host.run_git_proc
    refused = {("worktree", "-q"): "error: unknown switch `q'",
               ("fetch", "--no-write-fetch-head"): "error: unknown option `no-write-fetch-head'"}

    def run(repo, args, **kwargs):
        for (command, option), said in refused.items():
            if args[0] == command and option in args:
                return subprocess.CompletedProcess(args, 129, "", said + "\n")
        return real(repo, args, **kwargs)

    monkeypatch.setattr(second_host, "run_git_proc", run)


def test_a_publish_works_with_the_options_of_an_old_git(hosts, monkeypatch):
    root, target = hosts
    clone = root / "clone"
    git(root, "clone", "-q", "--no-tags", str(root / "origin.git"), str(clone))
    git(clone, "remote", "add", "second", str(root / "second.git"))
    _as_git_2_18(monkeypatch)
    (result,) = _publish(Target(clone, "origin", "second"))["results"]
    assert result["state"] == "published", result["detail"]


def test_only_the_latest_release_is_sent_unless_an_older_pin_is_picked(hosts):
    root, target = hosts
    _release(target.checkout, "1.1.0")
    git(target.checkout, "push", "-q", "origin", "main", "ratchets-v1.1.0")
    pinned = [PinnedRepo("app", "app", root / "app", PACKAGES[0], "1.0.0", "fleet-ratchets==1.0.0")]
    assert [(r.version, r.latest) for r in releases(target, pinned, "")] == [("1.1.0", True), ("1.0.0", False)]

    def send(*picked):
        progress = StepProgress()
        progress.begin()
        second_host_publish.publish(target, pinned, "", progress, picked)
        return [r["tag"] for r in progress.snapshot()["results"]]

    assert send() == ["ratchets-v1.1.0"]
    assert _second_tag(root) == "ratchets-v1.1.0"
    assert send("ratchets-v1.0.0") == ["ratchets-v1.0.0"]
    assert _second_tag(root).split() == ["ratchets-v1.0.0", "ratchets-v1.1.0"]


def test_the_read_back_says_what_the_host_reports(hosts, monkeypatch):
    root, target = hosts
    real = second_host_publish.read_tags
    monkeypatch.setattr(second_host_publish, "read_tags",
                        lambda t, remote: {k: TagRef("0" * 40, "1" * 40) for k in real(t, remote)})
    (result,) = _publish(target)["results"]
    assert result["state"] == "failed" and "then lists the tag at another commit" in result["detail"]


def test_the_registry_is_read_with_no_saved_token(monkeypatch, tmp_path):
    from src.clients import glab_signin

    seen = tmp_path / "seen.json"
    fake = tmp_path / "glab.py"
    fake.write_text(
        "import json, os, sys\n"
        f"open({str(seen)!r}, 'w').write(json.dumps([os.environ.get('GITLAB_TOKEN'), os.environ['GITLAB_HOST']]))\n"
        "print(json.dumps([{'name': 'fleet-ratchets', 'version': '1.0.0', 'id': 7},"
        " {'name': 'fleet-ratchets-extra', 'version': '1.0.0', 'id': 8}]))\n", encoding="utf-8")
    monkeypatch.setenv("LAUNCHER_GLAB_CMD", json.dumps([sys.executable, str(fake)]))
    for var in glab_signin.TOKEN_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(glab_signin, "env_file_token", lambda: ("saved-token", ""))
    assert gitlab_packages.package_ids("grp/source", "fleet-ratchets", "gitlab.example.com") == {"1.0.0": [7]}
    assert json.loads(seen.read_text()) == [None, "gitlab.example.com"]


def test_a_clean_message_holds_no_credential():
    assert second_host.clean("fatal: 'https://me:secret@git.example.com/x.git' not found") == \
        "fatal: 'https://git.example.com/x.git' not found"


@pytest.mark.parametrize("digests", [(None, None), (WHEEL, None)])
def test_a_registry_that_omits_digests_is_unknown_and_nothing_is_sent(hosts, monkeypatch, digests):
    root, target = hosts
    git(target.checkout, "push", "-q", "second", "ratchets-v1.0.0")
    fake = root / "glab.py"
    fake.write_text(f"print({json.dumps([{'file_sha256': d} for d in digests])!r})\n", encoding="utf-8")
    monkeypatch.setenv("LAUNCHER_GLAB_CMD", json.dumps([sys.executable, str(fake)]))
    monkeypatch.setattr(second_host.gitlab_packages, "package_ids", lambda project, package, host: {"1.0.0": [7]})
    monkeypatch.setattr(second_host.gitlab_packages, "file_digests", _REAL_FILE_DIGESTS)
    (release,) = releases(target, [], "")
    assert release.state == "unknown" and "omits file SHA-256" in release.why
    (result,) = _publish(target)["results"]
    assert result["state"] == "unknown"
    assert not (root / "calls.txt").exists(), "the publisher is not run again"


_GLAB = """
import json, pathlib, sys
root, argv = pathlib.Path(__file__).parent, sys.argv[1:]
store = root / "registry.json"
held, path = json.loads(store.read_text()), argv[-1].split("?")[0]
ids = {100 + n: ver for n, ver in enumerate(["0.9.0", "1.0.0"])}
if "DELETE" in argv:
    with (root / "calls.txt").open("a") as fh:
        fh.write("delete " + path + chr(10))
    del held[ids[int(path.rsplit("/", 1)[1])]]
    store.write_text(json.dumps(held))
elif path.endswith("/package_files"):
    print(json.dumps([{"file_sha256": d} for d in held[ids[int(path.split("/")[-2])]]]))
else:
    print(json.dumps([{"name": "fleet-ratchets", "version": v, "id": n} for n, v in ids.items() if v in held]))
"""
_UPLOAD = 'class Forge:\n    def upload(self, d):\n        self._api("packages/pypi", "--form", f"version={d}"%s)\n'
_SENDS = _UPLOAD % ', "--form", f"sha256_digest={d}"'
_UPLOADER = Path("scripts") / "ratchets" / "update_bot" / "forge.py"
# The field named only in a comment is not sent.
_BARE = _UPLOAD % "" + "# sha256_digest= is not sent\n"


@pytest.fixture
def hashless(hosts, monkeypatch):
    """The second host with the tag, and two versions listed without digests behind a fake ``glab``."""
    root, target = hosts
    git(target.checkout, "push", "-q", "second", "ratchets-v1.0.0")
    (root / "registry.json").write_text(json.dumps({"0.9.0": [None], "1.0.0": [None, None]}), encoding="utf-8")
    (root / "glab.py").write_text(_GLAB, encoding="utf-8")
    monkeypatch.setenv("LAUNCHER_GLAB_CMD", json.dumps([sys.executable, str(root / "glab.py")]))
    monkeypatch.setattr(second_host.gitlab_packages, "package_ids", _REAL_PACKAGE_IDS)
    monkeypatch.setattr(second_host.gitlab_packages, "file_digests", _REAL_FILE_DIGESTS)
    uploader = target.checkout / _UPLOADER
    uploader.parent.mkdir(parents=True)
    uploader.write_text(_SENDS, encoding="utf-8")
    return root, target


def _repair(target: Target) -> dict:
    progress = StepProgress()
    progress.begin()
    second_host_publish.publish(target, [], "", progress, ["ratchets-v1.0.0"], repair=True)
    (result,) = progress.snapshot()["results"]
    return result


def _calls(root: Path) -> list:
    path = root / "calls.txt"
    return [line.split()[0] for line in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.parametrize("files, state, repairable", [
    ([None, None], "unknown", True), ([WHEEL, None], "unknown", True),
    ([WHEEL, "c" * 64], "missing-files", False), ([WHEEL, SDIST], "in-sync", False)])
def test_only_files_listed_without_digests_are_repairable(hashless, files, state, repairable):
    root, target = hashless
    (root / "registry.json").write_text(json.dumps({"1.0.0": files}), encoding="utf-8")
    (release,) = releases(target, [], "")
    assert (release.state, release.to_dict().get("repairable")) == (state, repairable)
    assert release.channel == "GitLab package registry"
    assert release.fix == {"unknown": second_host._REPAIR, "missing-files": "Publish sends them", "in-sync": ""}[state]


def test_a_tag_without_digests_is_not_repairable_and_says_it_needs_a_new_release(hashless):
    root, target = hashless
    _release(target.checkout, "1.1.0", record=False)
    for name in ("origin", "second"):
        git(target.checkout, "push", "-q", name, "ratchets-v1.1.0")
    (release,) = releases(target, [], "")
    assert (release.version, release.state, release.repairable) == ("1.1.0", "unknown", False)
    assert "only a new release" in release.why


def test_repair_replaces_that_one_version_after_a_dry_run_and_confirms_its_digests(hashless):
    root, target = hashless
    result = _repair(target)
    assert result["state"] == "published", result["detail"]
    assert _calls(root) == ["dry", "delete", "real"]
    assert "delete projects/" in (root / "calls.txt").read_text() and "/packages/101\n" in (root / "calls.txt").read_text()
    assert json.loads((root / "registry.json").read_text()) == {"0.9.0": [None], "1.0.0": [WHEEL, SDIST]}
    assert _state(target) == "in-sync"


@pytest.mark.parametrize("code, why", [(_BARE, "pull the release checkout"), (None, "could not tell"),
                                       ("def upload(: broken", "could not tell"), ("x = 1", "could not tell")])
def test_repair_deletes_nothing_while_the_publisher_is_not_seen_to_send_digests(hashless, code, why):
    root, target = hashless
    uploader = target.checkout / _UPLOADER
    uploader.unlink() if code is None else uploader.write_text(code, encoding="utf-8")
    result = _repair(target)
    assert result["state"] == "refused" and why in result["detail"]
    assert _calls(root) == []


@pytest.mark.parametrize("mode, state, why, calls", [
    ("mismatch", "failed", "does not match the digests", ["dry"]),
    ("bare", "unknown", "still sends no digests: pull the release checkout", ["dry", "delete", "real"]),
    ("unconfirmed", "unknown", "without digests was deleted", ["dry", "delete", "real"])])
def test_a_repair_that_is_not_read_back_is_never_published(hashless, mode, state, why, calls):
    root, target = hashless
    (root / "mode.txt").write_text(mode, encoding="utf-8")
    result = _repair(target)
    assert result["state"] == state and why in result["detail"]
    assert _calls(root) == calls


def test_a_published_word_the_host_does_not_bear_out_is_unknown(hashless, monkeypatch):
    root, target = hashless
    real = second_host_publish.read_again

    def other_bytes(*args):
        (root / "registry.json").write_text(json.dumps({"1.0.0": [WHEEL, "c" * 64]}), encoding="utf-8")
        return real(*args)

    monkeypatch.setattr(second_host_publish, "read_again", other_bytes)
    result = _repair(target)
    assert result["state"] == "unknown" and "now reads missing-files" in result["detail"]


def test_the_delete_reads_the_version_again_and_refuses_what_changed(hashless, monkeypatch):
    root, target = hashless
    registry = second_host.Registry(target, "")
    (root / "registry.json").write_text(json.dumps({"1.0.0": [WHEEL, SDIST]}), encoding="utf-8")
    with pytest.raises(second_host.HostError, match="no longer listed without digests"):
        registry.delete_hashless("fleet-ratchets", "1.0.0")
    (root / "registry.json").write_text(json.dumps({"0.9.0": [None], "1.0.0": [None]}), encoding="utf-8")
    monkeypatch.setattr(second_host.gitlab_packages, "package_ids", lambda *args: {"1.0.0": [100, 101]})
    with pytest.raises(second_host.HostError, match="2 times"):
        second_host.Registry(target, "").delete_hashless("fleet-ratchets", "1.0.0")
    assert _calls(root) == []
