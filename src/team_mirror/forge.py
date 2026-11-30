"""Opening and merging the mirror PR, chosen from the team URL's host.

* ``github`` (github.com): ``gh pr create`` then ``gh pr merge --squash``.
* ``gitlab`` (any other https/ssh host): ``glab mr create`` then ``glab mr merge --squash``,
  both naming the project by its full URL and run through :mod:`src.clients.glab_cli`.
* ``local`` (a path or ``file://`` URL): no PR exists, so "Publish and merge"
  pushes the commit straight to the team branch and "Open PR only" leaves it
  on the ``mirror/<date-time>-<commit>`` branch.

``gh`` signs in on its own; ``glab`` gets the sign-in
:mod:`src.clients.glab_signin` resolves. A merge the host refuses (a protected
branch, a required review) is not an error: the result says the PR is open and
carries its link.

``glab mr merge`` sets auto-merge by default, so while a pipeline runs it exits 0
with the request still open. A GitLab verdict is therefore the request's state
read back after the command, never the exit code: :data:`MERGED`,
:data:`QUEUED`, :data:`OPENED`, or :data:`UNCONFIRMED` when it cannot be read.

GitLab answers 405 to a merge of a request that cannot merge *at that moment*,
and a request opened a second ago is still being checked. So before merging,
the request's ``detailed_merge_status`` is read until GitLab has checked it; a
named blocker (a draft, conflicts, a missing approval) is reported by name and
no merge is tried.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlparse

from src.clients import glab_cli, glab_signin
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

GITHUB, GITLAB, LOCAL = "github", "gitlab", "local"
# What :func:`source_of` adds: an origin on neither forge, and no origin that could be read.
OTHER, UNKNOWN = "other", "unknown"
# Creating or merging a PR is one API round-trip, slower on a cold CLI.
_CLI_TIMEOUT = 90.0
_SCP_RE = re.compile(r"^[\w.-]+@(?P<host>[\w.-]+):(?P<path>.+)$")
_URL_RE = re.compile(r"https?://\S+")
_MR_IID_RE = re.compile(r"/-/merge_requests/(\d+)")

# What became of an opened request; a publish reports these words as its result.
MERGED, OPENED, QUEUED, UNCONFIRMED = "merged", "pr_opened", "merge_queued", "merge_unconfirmed"

# Statuses GitLab shows while it works out whether a request can merge.
_PENDING = frozenset({"unchecked", "checking", "preparing", "approvals_syncing"})
# A pipeline must pass first: glab's merge then sets the request to merge when it does.
_PIPELINE = frozenset({"ci_must_pass", "ci_still_running"})
# Seconds between status reads; a fresh request is usually checked within a second or two.
_CHECK_WAITS = (1.0, 2.0, 4.0, 8.0)
_sleep = time.sleep
# What stops a merge, in the card's words; any other status is named as GitLab spells it.
_BLOCKERS = {
    "draft_status": "it is a draft",
    "conflict": "it has merge conflicts",
    # Only a fast-forward or semi-linear merge method asks for this, so the card names the setting.
    "need_rebase": ("the project merges only by fast-forward or with semi-linear history and the target "
                    "branch moved on, so it needs a rebase onto it"),
    "not_approved": "it needs approval",
    "requested_changes": "a reviewer requested changes",
    "discussions_not_resolved": "it has unresolved discussions",
    "blocked_status": "another merge request blocks it",
    "not_open": "it is not open",
    "external_status_checks": "its external status checks have not passed",
    "jira_association_missing": "its title or description names no Jira issue",
    "security_policy_violations": "a security policy blocks it",
    "locked_paths": "it changes locked paths",
    "locked_lfs_files": "it changes locked LFS files",
}


class ForgeError(RuntimeError):
    """The PR could not be opened; the message is the one the page shows."""


@dataclass(frozen=True)
class Remote:
    kind: str
    host: str = ""
    path: str = ""  # owner/repo (GitHub) or group/sub/project (GitLab)
    scheme: str = "https"

    @property
    def web_url(self) -> str:
        """The project's full URL: the one form glab never reads as a group on another host."""
        return f"{self.scheme}://{self.host}/{self.path}"


@dataclass(frozen=True)
class PrResult:
    url: str
    result: str  # MERGED, OPENED, QUEUED or UNCONFIRMED
    note: str = ""

    @property
    def merged(self) -> bool:
        return self.result == MERGED


def remote_of(team_url: str) -> Remote:
    """Which forge serves ``team_url``, and the repo path its CLI names."""
    scp = _SCP_RE.match(team_url)
    scheme = "https"
    if scp:
        host, path = scp.group("host"), scp.group("path")
        name = host
    else:
        parsed = urlparse(team_url)
        if parsed.scheme in ("", "file") or len(parsed.scheme) == 1:  # a path, or a drive letter
            return Remote(LOCAL)
        name, path = parsed.hostname or "", parsed.path
        host = name
        if parsed.scheme in ("http", "https"):
            # A web URL's port is the API's port; an ssh port is not.
            host, scheme = parsed.netloc.rsplit("@", 1)[-1], parsed.scheme
    path = path.strip("/")
    path = path[:-4] if path.endswith(".git") else path
    kind = GITHUB if name.lower() == "github.com" else GITLAB
    return Remote(kind, host, path, scheme)


def source_of(origin_url: Optional[str], gitlab_host: str = "") -> str:
    """Which forge a project's own ``origin`` is on: :data:`GITHUB`, :data:`GITLAB`, :data:`OTHER` or :data:`UNKNOWN`.

    Stricter than :func:`remote_of`'s kind, which takes any other host of a team
    URL for GitLab: here GitLab is gitlab.com or the configured ``gitlab_host``.
    """
    if not origin_url:
        return UNKNOWN
    try:
        remote = remote_of(origin_url)
        # Hosts are compared without a port: an ssh remote's is not the web one.
        host = urlparse(f"//{remote.host}").hostname
        own = urlparse(f"//{glab_signin.host_name(gitlab_host)}").hostname
    except ValueError:
        return UNKNOWN
    if remote.kind == GITHUB:
        return GITHUB
    return GITLAB if host and host in (glab_signin.DEFAULT_HOST, own) else OTHER


def _run(argv: Sequence[str], *, host: str = "") -> str:
    """One ``gh`` or ``glab`` command; ``host`` is the GitLab host of a ``glab`` one."""
    if argv[0] == "glab":
        try:
            return glab_cli.run(list(argv[1:]), host=host, timeout=_CLI_TIMEOUT)
        except glab_cli.GlabError as exc:
            raise ForgeError(str(exc)) from exc
    try:
        proc = subprocess.run(
            list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=_CLI_TIMEOUT, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ForgeError(f"{argv[0]} could not run: {type(exc).__name__}") from exc
    if proc.returncode != 0:
        lines = [l.strip() for l in (proc.stderr or proc.stdout or "").splitlines() if l.strip()]
        raise ForgeError(f"{argv[0]} {argv[1]} {argv[2]}: {lines[-1] if lines else 'exit ' + str(proc.returncode)}")
    return proc.stdout


def _pr_url(out: str) -> str:
    urls: List[str] = _URL_RE.findall(out)
    if not urls:
        raise ForgeError("the PR was created but its link was not printed")
    return urls[-1]


def _mr_view(remote: Remote, url: str) -> Dict[str, Any]:
    """The request as GitLab shows it now, with a readable ``state``; :class:`ForgeError` otherwise."""
    found = _MR_IID_RE.search(url)
    if not found:
        raise ForgeError("the link names no merge request number")
    out = _run(["glab", "mr", "view", found.group(1), "--repo", remote.web_url, "--output", "json"],
               host=remote.host)
    try:
        data = json.loads(out)
    except ValueError:
        data = None
    state = data.get("state") if isinstance(data, dict) else None
    if not isinstance(state, str) or not state:
        raise ForgeError("glab mr view gave no readable state")
    return data


def _merge_status(data: Dict[str, Any]) -> str:
    """The request's ``detailed_merge_status``; empty when GitLab gave none (an older server)."""
    status = data.get("detailed_merge_status")
    return status if isinstance(status, str) else ""


def _checked_status(remote: Remote, url: str) -> str:
    """The merge status once GitLab has finished checking, or the last one read; empty when unreadable."""
    status = ""
    for wait in (*_CHECK_WAITS, None):
        try:
            status = _merge_status(_mr_view(remote, url))
        except ForgeError as exc:
            logger.warning("⚠️ team mirror: could not read the merge status of %s (%s)", url, exc)
            return ""
        logger.info("ℹ️ team mirror: %s merge status is %s", url, status or "not given")
        if status not in _PENDING or wait is None:
            return status
        _sleep(wait)
    return status


def _blocker(status: str) -> str:
    """Why GitLab will not merge a request with this status; empty when nothing named stops it."""
    if not status or status == "mergeable" or status in _PENDING or status in _PIPELINE:
        return ""
    return _BLOCKERS.get(status, f"GitLab shows its merge status as {status}")


def _pipeline_status(data: Dict[str, Any]) -> str:
    """The status of the request's latest pipeline; empty when it has none or GitLab gave none."""
    pipeline = data.get("head_pipeline")
    status = pipeline.get("status") if isinstance(pipeline, dict) else None
    return status if isinstance(status, str) else ""


def _refusal_reason(status: str, refusal: str, pipeline: str = "") -> str:
    """The card's words for a merge the host refused, from the statuses read after it."""
    if status in _PENDING:
        return "GitLab was still checking whether it can merge, so merge it on the forge"
    if status in _PIPELINE and pipeline == "failed":
        return "its pipeline failed, so it can merge only once a new pipeline passes"
    if status in _PIPELINE:
        return "its pipeline must pass first, and auto-merge could not be set"
    blocker = _blocker(status)
    if blocker:
        return blocker
    if "405" in refusal:  # GitLab's answer to a request that cannot merge at that moment
        return f"GitLab could not merge it at that moment, so merge it on the forge ({refusal})"
    return f"the host did not allow merging from here: {refusal}"


def _gitlab_verdict(remote: Remote, url: str, refusal: str) -> PrResult:
    """What the merge command did to the request; ``refusal`` is its failure, empty on exit 0."""
    try:
        data = _mr_view(remote, url)
    except ForgeError as exc:
        logger.warning("⚠️ team mirror: the merge of %s is not confirmed (%s)", url, exc)
        said = f"the merge command failed ({refusal}) and " if refusal else ""
        return PrResult(url, UNCONFIRMED, f"{said}the request's state could not be read: {exc}")
    state, status = data["state"], _merge_status(data)
    logger.info("ℹ️ team mirror: %s is %s (merge status %s) after the merge command", url, state,
                status or "not given")
    if state == "merged":
        return PrResult(url, MERGED)
    if refusal:
        return PrResult(url, OPENED, _refusal_reason(status, refusal, _pipeline_status(data)))
    if state == "opened":
        return PrResult(url, QUEUED)
    if state == "locked":  # GitLab holds the request while it merges it
        return PrResult(url, UNCONFIRMED, "GitLab was still merging the request when it was read")
    return PrResult(url, OPENED, f"GitLab shows the request {state}")


def open_and_merge(remote: Remote, head: str, base: str, title: str, body: str, *, merge: bool) -> PrResult:
    """Open the PR from ``head`` into ``base`` and, with ``merge``, squash-merge it."""
    if remote.kind == GITHUB:
        url = _pr_url(_run(["gh", "pr", "create", "--repo", remote.path, "--head", head, "--base", base,
                            "--title", title, "--body", body]))
        merge_argv = ["gh", "pr", "merge", url, "--squash", "--delete-branch"]
    elif remote.kind == GITLAB:
        url = _pr_url(_run(["glab", "mr", "create", "--repo", remote.web_url, "--source-branch", head,
                            "--target-branch", base, "--title", title, "--description", body, "--yes"],
                           host=remote.host))
        merge_argv = ["glab", "mr", "merge", url, "--repo", remote.web_url, "--squash", "--yes",
                      "--remove-source-branch"]
    else:
        raise ForgeError("a local team repo has no PRs")
    logger.info("✅ team mirror: opened %s", url)
    if not merge:
        return PrResult(url, OPENED)
    if remote.kind == GITLAB:
        blocker = _blocker(_checked_status(remote, url))
        if blocker:
            logger.info("ℹ️ team mirror: not merging %s: %s", url, blocker)
            return PrResult(url, OPENED, f"GitLab will not merge it yet: {blocker}")
    refusal = ""
    try:
        _run(merge_argv, host=remote.host if remote.kind == GITLAB else "")
    except ForgeError as exc:
        logger.warning("⚠️ team mirror: the host did not merge %s (%s)", url, exc)
        refusal = str(exc)
    if remote.kind == GITLAB:
        return _gitlab_verdict(remote, url, refusal)
    if refusal:
        return PrResult(url, OPENED, f"the host did not allow merging from here: {refusal}")
    logger.info("✅ team mirror: merged %s", url)
    return PrResult(url, MERGED)

