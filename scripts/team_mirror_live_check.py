"""Live end-to-end check of Team Mirror's GitLab route against one test project.

Not part of the gate: it needs the network, a GitLab sign-in (the Settings
token location, else glab's own) and the private project the webapp config's
``team_mirror_test_project`` names. It publishes a scratch personal repo through
Lite's own :func:`src.team_mirror.publish.publish` and
:func:`src.team_mirror.forge.open_and_merge`, with the project's merge settings
set per case, and checks each result, its card text and the request's
description. Every write goes to that one project: it refuses any project
whose path differs from the configured one or whose description lacks
:data:`MARKER`, and it cleans up only its own requests and ``mirror/`` branches.

    python -m scripts.team_mirror_live_check            # run every case
    python -m scripts.team_mirror_live_check --create   # first run: create the project

Output names the project only as ``<test project>``; the token never leaves
:mod:`src.clients.glab_cli`.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

from src.clients import glab_cli, glab_signin
from src.git_utils import run_git_proc
from src.team_mirror import forge, publish, scan, snapshot
from src.team_mirror.links import MirrorLink
from src.webapp_config import WebappConfig, load_webapp_config

logger = logging.getLogger("team_mirror_live_check")

# A project the check may write to says this in its description, so a URL
# typed into the config by mistake can never name a real team repo.
MARKER = "Scratch project for the App Launcher Lite Team Mirror live check"
_DESCRIPTION = f"{MARKER}. Safe to empty; never holds real work."
_API_TIMEOUT = 60.0
_GIT_TIMEOUT = 120.0
# A pipeline that sleeps a little, then passes; it runs for merge requests only.
_CI_FILE = """live-check:
  script:
    - sleep 20
    - echo passed
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
"""
# Settings every case starts from, and the run restores.
_BASELINE = {"squash_option": "default_off", "merge_method": "merge",
             "only_allow_merge_if_pipeline_succeeds": "false"}
# How long a queued merge may wait on its pipeline: runner pickup on a shared
# runner is usually under two minutes.
_PIPELINE_WAIT_SECONDS = 600.0
_PIPELINE_POLL_SECONDS = 10.0
# GitLab.com's failure reason for a pipeline an unverified account started.
_UNVERIFIED = "user not being verified"
_IID_RE = re.compile(r"/-/merge_requests/(\d+)")


class Refused(RuntimeError):
    """The check will not run: the message says why."""


@dataclass
class Step:
    name: str
    ok: Optional[bool]  # None: the outcome could not be established
    detail: str


@dataclass
class Report:
    steps: List[Step] = field(default_factory=list)

    def add(self, name: str, ok: Optional[bool], detail: str) -> None:
        self.steps.append(Step(name, ok, detail))
        word = "PASS" if ok else "UNKNOWN" if ok is None else "FAIL"
        logger.info("%s %s: %s", word, name, detail)

    @property
    def green(self) -> bool:
        return bool(self.steps) and all(s.ok for s in self.steps)


def card_text(result: Dict[str, Any]) -> str:
    """The publish sheet's line for a result, as ``outcome()`` in ``static/apps/team-mirror.js`` words it."""
    r = result.get("result")
    if r == "merged":
        return "Published and merged."
    if r == "pr_opened":
        return f"PR opened, not merged: {result.get('note') or 'the host did not merge it'}."
    if r == "merge_queued":
        return "MR opened, set to merge when its pipeline passes."
    if r == "merge_unconfirmed":
        return f"MR opened, merge not confirmed: {result.get('note')}."
    if r == "branch_pushed":
        return f"Pushed to the branch {result.get('branch')}."
    if r == "up_to_date":
        return "Already up to date."
    if r == "blocked":
        return "The privacy scan stopped the publish."
    if r == "needs_confirmation":
        return "The team repo changed: confirm replacing its changes."
    return str(result.get("error") or "Not published.")


class TestProject:
    """The one GitLab project the check writes to; every API call names its id, never a path given later."""

    def __init__(self, remote: forge.Remote, data: Dict[str, Any]) -> None:
        self.remote = remote
        self.id = int(data["id"])

    def api(self, method: str, path: str, **fields: str) -> Any:
        args = ["api", "--method", method, f"projects/{self.id}{path}"]
        for key, value in fields.items():
            args += ["-f", f"{key}={value}"]
        out = glab_cli.run(args, host=self.remote.host, timeout=_API_TIMEOUT)
        return json.loads(out) if out.strip() else None

    def configure(self, **settings: str) -> None:
        self.api("PUT", "", **settings)

    def merge_request(self, iid: int) -> Dict[str, Any]:
        return self.api("GET", f"/merge_requests/{iid}")

    def pipeline_failure(self, iid: int) -> str:
        """GitLab's reason the request's latest pipeline failed (REST has none); empty when it names none."""
        query = ('query($p: ID!, $i: String!) { project(fullPath: $p) { mergeRequest(iid: $i) '
                 '{ headPipeline { failureReason } } } }')
        out = glab_cli.run(["api", "graphql", "-f", f"query={query}", "-f", f"p={self.remote.path}",
                            "-f", f"i={iid}"], host=self.remote.host, timeout=_API_TIMEOUT)
        node = (((json.loads(out).get("data") or {}).get("project") or {}).get("mergeRequest") or {})
        return str((node.get("headPipeline") or {}).get("failureReason") or "")

    def open_requests(self) -> List[Dict[str, Any]]:
        return self.api("GET", "/merge_requests?state=opened&per_page=100") or []

    def mirror_branches(self) -> List[str]:
        rows = self.api("GET", "/repository/branches?search=%5Emirror%2F&per_page=100") or []
        return [row["name"] for row in rows if str(row.get("name", "")).startswith("mirror/")]

    def close_request(self, iid: int) -> None:
        self.api("PUT", f"/merge_requests/{iid}", state_event="close")

    def delete_branch(self, name: str) -> None:
        try:
            self.api("DELETE", f"/repository/branches/{quote(name, safe='')}")
        except glab_cli.GlabError as exc:
            # GitLab's branch list trails a delete by a moment, so a listed branch may be gone already.
            if "404" not in str(exc):
                raise

    def clean(self) -> str:
        """Close every open request and delete every ``mirror/`` branch; what was done, in words."""
        requests = self.open_requests()
        for mr in requests:
            self.close_request(int(mr["iid"]))
        branches = self.mirror_branches()
        for name in branches:
            self.delete_branch(name)
        self.configure(**_BASELINE)
        return f"closed {len(requests)} open request(s), deleted {len(branches)} mirror branch(es), settings reset"


def _get_project(remote: forge.Remote) -> Optional[Dict[str, Any]]:
    try:
        out = glab_cli.run(["api", f"projects/{quote(remote.path, safe='')}"], host=remote.host,
                           timeout=_API_TIMEOUT)
    except glab_cli.GlabError as exc:
        if "404" in str(exc):
            return None
        raise
    return json.loads(out)


def _create_project(remote: forge.Remote) -> Dict[str, Any]:
    """Create the test project, only in the signed-in account's own namespace."""
    user = json.loads(glab_cli.run(["api", "user"], host=remote.host, timeout=_API_TIMEOUT))
    namespace, _, name = remote.path.partition("/")
    if namespace.lower() != str(user.get("username", "")).lower() or not name or "/" in name:
        raise Refused("--create makes the project only directly under the signed-in account's own namespace")
    out = glab_cli.run(["api", "--method", "POST", "projects", "-f", f"name={name}", "-f", f"path={name}",
                        "-f", "visibility=private", "-f", "initialize_with_readme=true",
                        "-f", f"description={_DESCRIPTION}"], host=remote.host, timeout=_API_TIMEOUT)
    logger.info("ℹ️ created the private test project")
    return json.loads(out)


def open_test_project(cfg: WebappConfig, *, create: bool = False,
                      lookup: Callable[[forge.Remote], Optional[Dict[str, Any]]] = _get_project,
                      make: Callable[[forge.Remote], Dict[str, Any]] = _create_project) -> TestProject:
    """The configured test project, after every guard; :class:`Refused` otherwise."""
    url = (cfg.team_mirror_test_project or "").strip()
    if not url:
        raise Refused("team_mirror_test_project is empty in config/webapp_config.json: set it to the test project's URL")
    remote = forge.remote_of(url)
    if remote.kind != forge.GITLAB or not remote.path:
        raise Refused("team_mirror_test_project must be a GitLab project URL")
    if glab_signin.host_name(remote.host) != glab_signin.host_name(cfg.gitlab_host):
        raise Refused("the test project is not on the GitLab host set in Settings, so the sign-in would not reach it")
    data = lookup(remote)
    if data is None:
        if not create:
            raise Refused("the test project does not exist: run once with --create")
        data = make(remote)
    if str(data.get("path_with_namespace", "")).lower() != remote.path.lower():
        raise Refused("GitLab answered with a different project than the configured one")
    if MARKER not in str(data.get("description") or ""):
        raise Refused("the project's description lacks the live-check marker, so it is not the test project")
    if data.get("visibility") != "private":
        raise Refused("the test project must be private")
    return TestProject(remote, data)


class Workspace:
    """A scratch personal repo and the Team Mirror state of one run, all in a temp folder."""

    def __init__(self, cfg: WebappConfig, project: TestProject) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="lite-mirror-live-"))
        self.personal = self.root / "personal"
        self.personal.mkdir()  # runtime-write-exempt: the run's own mkdtemp folder, removed when it ends
        self.run_id = uuid.uuid4().hex[:8]
        # Commits take this computer's global git identity, as the mirror commit does.
        self._git(self.personal, "init", "-q", "-b", "main")
        self.team_url = f"{project.remote.web_url}.git"
        link = MirrorLink("live-check", self.team_url, "main")
        self.ctx = publish.Context(
            "live-check", self.personal, link, scan.clean_terms(cfg.mirror_scan_terms), hub_url="",
            scratch_root=self.root / "scratch", state_path=self.root / "state.json",
            status_path=self.root / "status.json", term_list=cfg.mirror_term_list_path)

    @staticmethod
    def _git(repo: Path, *args: str) -> str:
        proc = run_git_proc(repo, list(args), timeout=_GIT_TIMEOUT, no_prompt=True)
        # git's own text is left out: it can name the machine's account and address.
        if proc is None:
            raise RuntimeError(f"git {args[0]} did not run or timed out")
        if proc.returncode != 0:
            raise RuntimeError(f"git {args[0]} exited {proc.returncode}")
        return proc.stdout.strip()

    def commit(self, subject: str, *, ci: bool = False) -> str:
        """One personal commit that changes ``notes.txt``; ``ci`` keeps the pipeline file in the tree."""
        (self.personal / "README.md").write_text("# Live check\n\nA scratch app.\n", encoding="utf-8")  # runtime-write-exempt: the run's own mkdtemp folder, removed when it ends
        (self.personal / "notes.txt").write_text(f"run {self.run_id}: {subject}\n", encoding="utf-8")  # runtime-write-exempt: the run's own mkdtemp folder, removed when it ends
        ci_path = self.personal / ".gitlab-ci.yml"
        if ci:
            ci_path.write_text(_CI_FILE, encoding="utf-8")  # runtime-write-exempt: the run's own mkdtemp folder, removed when it ends
        elif ci_path.exists():
            ci_path.unlink()
        self._git(self.personal, "add", "-A")
        self._git(self.personal, "commit", "-q", "-m", subject)
        return subject

    def publish(self, mode: str) -> Dict[str, Any]:
        return publish.publish(self.ctx, mode=mode, confirm_team_changes=True)

    def move_team_main(self) -> None:
        """Land one commit on the team main straight from a clone, so a pushed branch falls behind it."""
        clone = self.root / "team"
        if not clone.exists():
            self._git(self.root, "clone", "-q", self.team_url, str(clone))
        self._git(clone, "pull", "-q", "--ff-only")
        (clone / "moved.txt").write_text(f"run {self.run_id}: team main moved\n", encoding="utf-8")  # runtime-write-exempt: the run's own mkdtemp folder, removed when it ends
        self._git(clone, "add", "-A")
        self._git(clone, "commit", "-q", "-m", "live check: team main moved")
        self._git(clone, "push", "-q", "origin", "HEAD:main")

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def _iid(result: Dict[str, Any]) -> Optional[int]:
    found = _IID_RE.search(str(result.get("url") or ""))
    return int(found.group(1)) if found else None


def _listed(project: TestProject, result: Dict[str, Any]) -> List[str]:
    """The commit subjects a request's description lists."""
    iid = _iid(result)
    if iid is None:
        return []
    text = str(project.merge_request(iid).get("description") or "")
    return [line[2:].strip() for line in text.splitlines() if line.startswith("- ")]


def _expect(report: Report, name: str, result: Dict[str, Any], want: str, card: str = "") -> bool:
    got = result.get("result")
    text = card_text(result)
    ok = got == want and (not card or card in text)
    report.add(name, ok, f"result {got}, card: {text}" + ("" if ok else f" (wanted {want}{', ' + card if card else ''})"))
    return ok


def _check_description(report: Report, name: str, project: TestProject, result: Dict[str, Any],
                       subjects: List[str]) -> None:
    listed = _listed(project, result)
    report.add(name, listed == subjects, f"the description lists {listed}" + (
        "" if listed == subjects else f" (wanted {subjects})"))


def case_merge(ws: Workspace, project: TestProject, report: Report) -> None:
    """Merge on: a first publish merges, and a second one lists only its new commit."""
    ws.commit(f"live check {ws.run_id}: first change")
    first = ws.publish(publish.MODE_MERGE)
    if _expect(report, "merge on, first publish", first, "merged", "Published and merged."):
        row = publish.status(ws.ctx)
        report.add("team main matches the personal main", row.get("state") == "up_to_date",
                   f"status {row.get('state')}")
    second = ws.commit(f"live check {ws.run_id}: second change")
    result = ws.publish(publish.MODE_MERGE)
    _expect(report, "merge on, second publish", result, "merged", "Published and merged.")
    _check_description(report, "second description lists only the new commit", project, result, [second])


def case_pr_only(ws: Workspace, project: TestProject, report: Report) -> None:
    """Merge off: the request opens and stays open."""
    subject = ws.commit(f"live check {ws.run_id}: opened only")
    result = ws.publish(publish.MODE_PR_ONLY)
    _expect(report, "merge off", result, "pr_opened", "PR opened, not merged")
    iid = _iid(result)
    state = project.merge_request(iid).get("state") if iid else None
    report.add("merge off leaves the request open", state == "opened", f"request state {state}")
    _check_description(report, "merge-off description lists only its commit", project, result, [subject])
    if iid:
        project.close_request(iid)


def case_pipeline(ws: Workspace, project: TestProject, report: Report) -> None:
    """A required pipeline: the merge is queued, then lands once the pipeline passes."""
    project.configure(only_allow_merge_if_pipeline_succeeds="true")
    try:
        ws.commit(f"live check {ws.run_id}: with a pipeline", ci=True)
        result = ws.publish(publish.MODE_MERGE)
        iid = _iid(result)
        why = project.pipeline_failure(iid) if iid and result.get("result") != "merge_queued" else ""
        if _UNVERIFIED in why:
            # Shared runners refuse an unverified account before any job starts: an owner step.
            report.add("pipeline required, merge on", None,
                       f"not established: {why} (card: {card_text(result)})")
            return
        if not _expect(report, "pipeline required, merge on", result, "merge_queued",
                       "set to merge when its pipeline passes"):
            return
        deadline = time.monotonic() + _PIPELINE_WAIT_SECONDS
        mr: Dict[str, Any] = {}
        while time.monotonic() < deadline:
            mr = project.merge_request(iid) if iid else {}
            if mr.get("state") != "opened":
                break
            time.sleep(_PIPELINE_POLL_SECONDS)
        pipeline = (mr.get("head_pipeline") or {}).get("status", "none")
        state = mr.get("state")
        report.add("queued merge lands after the pipeline passes", state == "merged" if state else None,
                   f"request {state or 'unread'}, pipeline {pipeline}")
    finally:
        project.configure(only_allow_merge_if_pipeline_succeeds="false")


def case_squash(ws: Workspace, project: TestProject, report: Report) -> None:
    """Lite merges with --squash: GitLab merges under 'Require', and under 'Do not allow' ignores it and merges."""
    try:
        project.configure(squash_option="always")
        ws.commit(f"live check {ws.run_id}: squash required")
        _expect(report, "squash 'Require'", ws.publish(publish.MODE_MERGE), "merged", "Published and merged.")
        project.configure(squash_option="never")
        ws.commit(f"live check {ws.run_id}: squash not allowed")
        result = ws.publish(publish.MODE_MERGE)
        _expect(report, "squash 'Do not allow'", result, "merged", "Published and merged.")
    finally:
        project.configure(squash_option="default_off")


def case_fast_forward(ws: Workspace, project: TestProject, report: Report) -> None:
    """Fast-forward merge with a source branch the team main moved past: the card names the setting."""
    project.configure(merge_method="ff")
    try:
        ws.commit(f"live check {ws.run_id}: behind the team main")
        opened = ws.publish(publish.MODE_PR_ONLY)
        iid, branch = _iid(opened), str(opened.get("branch") or "")
        if not iid or not branch:
            report.add("fast-forward, diverged", False, f"no request to diverge: {card_text(opened)}")
            return
        project.close_request(iid)
        ws.move_team_main()
        result = forge.open_and_merge(project.remote, branch, "main", f"Live check {ws.run_id}", "- diverged",
                                      merge=True)
        out = {"result": result.result, "note": result.note, "url": result.url}
        _expect(report, "fast-forward, diverged", out, "pr_opened", "fast-forward")
        if _iid(out):
            project.close_request(_iid(out))
    finally:
        project.configure(merge_method="merge")


CASES = (case_merge, case_pr_only, case_pipeline, case_squash, case_fast_forward)


class _Redact(logging.Filter):
    """Keeps the project's path and host out of every log line."""

    def __init__(self, *secrets: str) -> None:
        super().__init__()
        self.secrets = sorted({s for s in secrets if s}, key=len, reverse=True)

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        for secret in self.secrets:
            text = re.sub(re.escape(secret), "<test project>", text, flags=re.IGNORECASE)
        record.msg, record.args = text, ()
        return True


def _logging(cfg: WebappConfig, verbose: bool) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    remote = forge.remote_of(cfg.team_mirror_test_project.strip() or "local")
    handler.addFilter(_Redact(remote.web_url, remote.path, remote.host))
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING, handlers=[handler], force=True)
    logger.setLevel(logging.INFO)


def run(cfg: WebappConfig, *, create: bool = False) -> Report:
    report = Report()
    project = open_test_project(cfg, create=create)
    report.add("guard: configured private test project", True, "path, marker and visibility match")
    report.add("cleanup before", True, project.clean())
    ws = Workspace(cfg, project)
    try:
        for case in CASES:
            try:
                case(ws, project, report)
            except (publish.PublishBusy, snapshot.SnapshotError, forge.ForgeError, glab_cli.GlabError,
                    RuntimeError) as exc:
                report.add(case.__name__, False, f"stopped: {type(exc).__name__}: {exc}")
    finally:
        ws.close()
        try:
            report.add("cleanup after", True, project.clean())
        except glab_cli.GlabError as exc:
            report.add("cleanup after", False, f"{exc}")
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--create", action="store_true", help="create the private test project when missing")
    parser.add_argument("--verbose", action="store_true", help="also show Lite's own info log lines")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    cfg = load_webapp_config()
    _logging(cfg, args.verbose)
    try:
        report = run(cfg, create=args.create)
    except Refused as exc:
        logger.error("❌ refused: %s", exc)
        return 2
    passed = sum(1 for s in report.steps if s.ok)
    logger.info("%s %d of %d steps passed", "✅" if report.green else "❌", passed, len(report.steps))
    return 0 if report.green else 1


if __name__ == "__main__":
    sys.exit(main())
