"""Status, preview and publish for one linked project.

All three start by fetching both mains into the scratch repo (:func:`_fetch`).
A preview and a publish first fetch the app folder's own origin
(:mod:`src.team_mirror.origin`), so they read its newest main and can say that
the checkout lags; a status row does not. Up to date means the snapshot tree equals the team main's tree, worked out from
the fetched commits, so neither repo needs any bookkeeping. A status row stops
there: it builds no tree and scans nothing, and its last answer is saved so the
list shows it without a fetch. Preview and publish build the tree and scan every
file of it; publish re-runs every check itself and trusts nothing a preview
returned to the browser. The one thing a publish takes from it is the owner's
override, which names the findings reviewed and holds only while this scan
finds the same ones. A preview and a publish log each phase with its
duration, and :func:`preview_step` names the one a preview is in.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from src.clients import hub_endpoint
from src.clients import llm as llm_client
from src.team_mirror import forge, origin, scan, snapshot, state
from src.team_mirror.links import MirrorLink, work_identity

logger = logging.getLogger(__name__)

MODE_MERGE, MODE_PR_ONLY = "merge", "pr_only"
MODES = (MODE_MERGE, MODE_PR_ONLY)

# How long a saved status row is served before a fetch is due again; the page
# names it.
STATUS_TTL_SECONDS = 30 * 60
# The row fields that are saved. A git error message is not one: it can carry
# the team URL.
_SAVED_FIELDS = ("state", "behind", "published_before", "team_changes", "checked_at")
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# Team-main commits searched for Lite's own merged request: each costs a
# compare at most, and a request lies further back only after that many team commits.
_HAND_MERGE_LOOKBACK = 20
_PR_TEXT_TIMEOUT = 30.0
_PR_TEXT_MAX_TOKENS = 600
_PR_TEXT_PROMPT = (
    "You write the description of a pull request that brings a team repository up to date with "
    "its source. You get the commit subjects since the last update, newest first. Write a short "
    "summary paragraph, then a bullet list of the notable changes grouped by theme. Plain "
    "Markdown, no heading, no names of people, no links."
)

# One scratch work tree per project: a check, a preview and a publish of the
# same project take turns on it.
_LOCKS: Dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
# Project -> what its running preview is doing, in the sheet's words.
_STEPS: Dict[str, str] = {}


class PublishBusy(RuntimeError):
    """A check, preview or publish of the same project is already running."""


@dataclass(frozen=True)
class Context:
    """What every call needs about one project; the paths default to the runtime data root."""

    project: str
    project_dir: Path
    link: MirrorLink
    extra_terms: Tuple[str, ...] = ()
    hub_url: str = ""
    llm_model: str = ""  # Settings' hub model for the PR text; empty lets the hub client pick
    scratch_root: Optional[Path] = None
    state_path: Optional[Path] = None
    term_list: str = ""  # the term list's path from Settings; empty is the default lookup
    status_path: Optional[Path] = None


@dataclass
class _Fetched:
    repo: Path
    personal_sha: str
    team_sha: str
    last: Dict[str, Any]


@dataclass
class _Prepared(_Fetched):
    tree: str
    team_tree: str
    copy: origin.Origin  # the app folder against its origin

    @property
    def up_to_date(self) -> bool:
        return self.tree == self.team_tree


def preview_step(project: str) -> str:
    """What a running preview of ``project`` is doing; empty when none is."""
    return _STEPS.get(project, "")


def _step(ctx: Context, run: str, step: str) -> None:
    if run == "preview":
        _STEPS[ctx.project] = step


@contextmanager
def _phase(ctx: Context, run: str, phase: str, step: str = "") -> Iterator[None]:
    """Time one phase of ``run`` (``preview`` or ``publish``) into the log; a status check logs one line of its own."""
    if step:
        _step(ctx, run, step)
    started = time.monotonic()
    outcome = "failed after"
    try:
        yield
        outcome = "took"
    finally:
        if run:
            logger.info("ℹ️ team mirror: %s %s: %s %s %.2fs", run, ctx.project, phase, outcome,
                        time.monotonic() - started)


def _fetch(ctx: Context, run: str = "") -> _Fetched:
    repo = snapshot.scratch_repo(ctx.project, ctx.scratch_root)
    with _phase(ctx, run, "fetching the app's main", "Reading the app's main"):
        personal_sha = snapshot.fetch_personal(repo, ctx.project_dir)
    with _phase(ctx, run, "fetching the team main", "Fetching the team repo"):
        team_sha = snapshot.fetch_team(repo, ctx.link.team_url, ctx.link.branch)
    got = _Fetched(repo, personal_sha, team_sha, state.last_publish(ctx.project, ctx.state_path))
    return _adopt_hand_merge(ctx, got)


def _own_push(got: _Fetched, commit: snapshot.TeamCommit, ctx: Context) -> str:
    """The personal commit behind ``commit`` when it is Lite's request merged on the forge; else empty.

    A fast-forward lands the pushed commit itself, a merge commit has it as a
    merged (not first) parent, and a squash carries its tree. A team commit made
    on top of Lite's has it as its first parent and stays a team change.
    """
    for push in reversed([p for p in got.last.get("pushes") or [] if isinstance(p, dict)]):
        sent = str(push.get("commit") or "")
        if sent and (sent == commit.sha or sent in commit.parents[1:]) or push.get("tree") == commit.tree:
            return str(push.get("personal_sha") or "")
    # A state row written before pushes were kept has only the sent personal commit.
    legacy = str(got.last.get("sent_sha") or "")
    if not got.last.get("pushes") and _in_history(got, legacy) and snapshot.mirrors(
            got.repo, commit.sha, legacy, ctx.link.leave_out):
        return legacy
    return ""


def _adopt_hand_merge(ctx: Context, got: _Fetched) -> _Fetched:
    """Record Lite's request merged by hand on the forge as the last publish, so it is no team change."""
    if not got.last.get("pushes") and not got.last.get("sent_sha"):
        return got
    recorded = str(got.last.get("team_sha") or "") or None
    for commit in snapshot.team_line_since(got.repo, recorded, got.team_sha, _HAND_MERGE_LOOKBACK):
        personal_sha = _own_push(got, commit, ctx)
        if not personal_sha:
            continue
        state.record_publish(ctx.project, {
            "personal_sha": personal_sha,
            "team_sha": commit.sha,
            "published_at": _stamp(datetime.fromtimestamp(commit.committed, timezone.utc)),
            "pr_url": "",
        }, ctx.state_path)
        logger.info("ℹ️ team mirror: %s: team commit %s is a request Lite opened, merged on the forge",
                    ctx.project, commit.sha[:12])
        return dataclasses.replace(got, last=state.last_publish(ctx.project, ctx.state_path))
    return got


def _prepare(ctx: Context, run: str) -> _Prepared:
    # Before the personal main is read: this fetch is what makes it current.
    with _phase(ctx, run, "fetching the app's origin", "Fetching the app's origin"):
        copy = origin.check(ctx.project_dir)
    got = _fetch(ctx, run)
    with _phase(ctx, run, "building the tree", "Building the snapshot"):
        tree = snapshot.build_tree(got.repo, got.personal_sha, ctx.link.leave_out)
    return _Prepared(got.repo, got.personal_sha, got.team_sha, got.last, tree,
                     snapshot.tree_of(got.repo, got.team_sha), copy)


def _in_history(prep: _Fetched, sha: str) -> bool:
    return bool(sha) and snapshot.has_commit(prep.repo, sha) and snapshot.is_ancestor(prep.repo, sha, prep.personal_sha)


def _count_since(prep: _Fetched, since: str) -> Optional[int]:
    """Personal commits after ``since``; None when that point is not known."""
    return snapshot.count_between(prep.repo, since, prep.personal_sha) if _in_history(prep, since) else None


def _behind(prep: _Fetched) -> Optional[int]:
    """A status row's count: commits since the last merged publish."""
    return _count_since(prep, str(prep.last.get("personal_sha") or ""))


def _sent_point(prep: _Fetched) -> str:
    """Where the PR text and the preview's count start: the last publish sent, merged or not."""
    # A state row with no ``sent_sha`` still bounds both by its merged publish.
    return str(prep.last.get("sent_sha") or prep.last.get("personal_sha") or "")


def _pr_commits(prep: _Fetched) -> Tuple[List[str], str]:
    """The subjects the PR text describes, and the line it says instead when there are none."""
    since = _sent_point(prep)
    if not since:
        return [], "No earlier publish is recorded on this computer, so no commits are listed."
    if not _in_history(prep, since):
        return [], "Previous publish point unknown: it was not found in the app's main history, so no commits are listed."
    return snapshot.subjects_between(prep.repo, since, prep.personal_sha), "- Files brought up to date."


def _scan(ctx: Context, prep: _Prepared, run: str = "",
          texts: Optional[Callable[[], Sequence[Tuple[str, str]]]] = None) -> scan.ScanResult:
    files = snapshot.tree_files(prep.repo, prep.tree)
    _step(ctx, run, f"Privacy scan of {len(files)} files")
    result = scan.scan(snapshot.read_files(prep.repo, files), ctx.project_dir, ctx.extra_terms, texts,
                       ctx.term_list)
    if run:
        logger.info("ℹ️ team mirror: %s %s: privacy scan of %d files took %.2fs (%s)", run, ctx.project,
                    len(files), result.seconds, result.state)
    return result


def _draft_and_scan(ctx: Context, prep: _Prepared, run: str, title: str,
                    given: str = "") -> Tuple[str, str, scan.ScanResult]:
    """The PR text, its source, and the scan of the files, the title and that text.

    With no ``given`` text the hub drafts it while the files are scanned, so a
    slow hub costs only the time it takes beyond the scan.
    """
    subjects, empty_text = ([], "") if given else _pr_commits(prep)

    def draft() -> Tuple[str, str]:
        if given:
            return given, "edited"
        with _phase(ctx, run, "drafting the PR text"):
            return draft_pr_text(ctx, subjects, empty_text)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="team-mirror-pr-text") as pool:
        drafted = pool.submit(draft)

        def texts() -> Sequence[Tuple[str, str]]:
            if not drafted.done():
                _step(ctx, run, "Waiting for the PR text")
            return [("PR title", title), ("PR text", drafted.result()[0])]

        result = _scan(ctx, prep, run, texts)
        body, source = drafted.result()
    return body, source, result


def _team_changes(prep: _Fetched) -> List[Dict[str, str]]:
    recorded = str(prep.last.get("team_sha") or "") or None
    return [{"sha": sha, "subject": subject}
            for sha, subject in snapshot.team_commits_since(prep.repo, recorded, prep.team_sha)]


def _title(now: datetime) -> str:
    return f"Mirror update {now:%Y-%m-%d}"


def draft_pr_text(ctx: Context, subjects: List[str], empty_text: str) -> Tuple[str, str]:
    """The PR text and where it came from: ``hub``, or ``subjects`` when no hub is found or it is down.

    With no subjects the text is ``empty_text`` and the hub is not asked.
    """
    plain = "\n".join(f"- {s}" for s in subjects) or empty_text
    hub_url = hub_endpoint.resolve(ctx.hub_url).url if subjects else ""
    if not hub_url:
        return plain, "subjects"
    try:
        text = llm_client.summarize(hub_url, "\n".join(subjects), _PR_TEXT_PROMPT,
                                    feature="team-mirror", model=ctx.llm_model,
                                    max_tokens=_PR_TEXT_MAX_TOKENS, timeout=_PR_TEXT_TIMEOUT)
    except llm_client.LlmError as exc:
        logger.info("ℹ️ team mirror: the hub did not draft the PR text (%s); using the subjects", exc)
        return plain, "subjects"
    return text.strip(), "hub"


def status(ctx: Context) -> Dict[str, Any]:
    """One Mirrors-list row, worked out now: ``up_to_date``, ``behind`` or ``error``."""
    with _lock(ctx.project):
        return _status(ctx)


def _status(ctx: Context) -> Dict[str, Any]:
    started = time.monotonic()
    row: Dict[str, Any] = {"project": ctx.project, "checked_at": _stamp(datetime.now(timezone.utc))}
    try:
        got = _fetch(ctx)
        if snapshot.mirrors(got.repo, got.team_sha, got.personal_sha, ctx.link.leave_out):
            row.update(state="up_to_date", behind=0)
        else:
            row.update(state="behind", behind=_behind(got), published_before=bool(got.last.get("published_at")),
                       team_changes=len(_team_changes(got)))
    except snapshot.SnapshotError as exc:
        row.update(state="error", error=str(exc), transport=exc.transport)
    logger.info("ℹ️ team mirror: check %s: %s after %.2fs", ctx.project, row["state"], time.monotonic() - started)
    return row


def _link_key(link: MirrorLink) -> str:
    """What a saved row was worked out from: a changed link makes it nobody's."""
    return hashlib.sha256(json.dumps(link.as_row(), sort_keys=True).encode("utf-8")).hexdigest()


def _is_stale(checked_at: Any) -> bool:
    try:
        then = datetime.strptime(str(checked_at), _STAMP_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return not 0 <= (datetime.now(timezone.utc) - then).total_seconds() < STATUS_TTL_SECONDS


def last_row(ctx: Context) -> Dict[str, Any]:
    """The saved row, with no git and no network; ``stale`` says a check is due."""
    entry = state.saved_status(ctx.project, ctx.status_path)
    row = entry.get("row")
    if entry.get("link") != _link_key(ctx.link) or not isinstance(row, dict) or not row.get("state"):
        return {"project": ctx.project, "state": "unchecked", "stale": True}
    return {**row, "project": ctx.project, "stale": _is_stale(row.get("checked_at"))}


def cached_status(ctx: Context, *, refresh: bool = False) -> Dict[str, Any]:
    """:func:`last_row` while it is younger than :data:`STATUS_TTL_SECONDS`, else a fresh :func:`status`."""
    # Saved under the project's lock, so a publish can never be followed by the row it replaced.
    with _lock(ctx.project):
        saved = last_row(ctx)
        if not refresh and not saved["stale"]:
            return saved
        row = _status(ctx)
        kept = {key: row[key] for key in _SAVED_FIELDS if key in row}
        state.save_status(ctx.project, {"link": _link_key(ctx.link), "row": kept}, ctx.status_path)
    return {**row, "stale": False}


def forget_status(project: str, path: Optional[Path] = None) -> None:
    state.save_status(project, None, path)


def preview(ctx: Context, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Everything the Preview sheet shows; nothing is written to either repo."""
    lock = _lock(ctx.project)
    started = time.monotonic()
    if not lock.acquire(blocking=False):
        _STEPS[ctx.project] = "Waiting for another check of this app"
        lock.acquire()
    try:
        return _preview(ctx, now or datetime.now(timezone.utc))
    finally:
        _STEPS.pop(ctx.project, None)
        lock.release()
        logger.info("ℹ️ team mirror: preview %s: ended after %.2fs", ctx.project, time.monotonic() - started)


def _preview(ctx: Context, moment: datetime) -> Dict[str, Any]:
    prep = _prepare(ctx, "preview")
    identity, identity_error = work_identity(prep.repo)
    base = {"project": ctx.project, "host": forge.remote_of(ctx.link.team_url).kind,
            "identity": identity.__dict__ if identity else None, "identity_error": identity_error,
            "left_out": list(ctx.link.leave_out), "origin": prep.copy.as_dict()}
    if prep.up_to_date:
        return {**base, "up_to_date": True, "changes": [], "can_publish": False}
    title = _title(moment)
    body, source, result = _draft_and_scan(ctx, prep, "preview", title)
    with _phase(ctx, "preview", "listing the changes", "Comparing the files"):
        team = _team_changes(prep)
        changes = snapshot.changes(prep.repo, prep.team_sha, prep.tree)
    return {
        **base,
        "up_to_date": False,
        "new_commits": _count_since(prep, _sent_point(prep)),
        "publish_recorded": bool(_sent_point(prep)),
        "changes": [{"status": c.status, "path": c.path} for c in changes],
        "scan": result.as_dict(),
        "team_changes": team,
        "needs_confirmation": bool(team),
        "pr_title": title,
        "pr_body": body,
        "pr_body_source": source,
        "can_publish": result.state == scan.CLEAR and identity is not None,
    }


def _lock(project: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(project, threading.Lock())


def publish(
    ctx: Context,
    *,
    mode: str = MODE_MERGE,
    confirm_team_changes: bool = False,
    pr_body: Optional[str] = None,
    publish_anyway: str = "",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Publish one snapshot. ``result`` is one of ``up_to_date``, ``blocked``, ``no_identity``,
    ``identity_unknown``, ``needs_confirmation``, ``merged``, ``pr_opened``, ``merge_queued``, ``merge_unconfirmed``
    or ``branch_pushed``; of the request results only ``merged`` is recorded as published,
    while every one of them moves where the next PR text starts. ``publish_anyway`` is the scan ``review`` the owner chose to publish over;
    empty is the switch off.

    :class:`snapshot.SnapshotError` / :class:`forge.ForgeError` propagate for a
    step that failed outright; :class:`PublishBusy` when one is already running.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    with _writing(ctx):
        moment = now or datetime.now(timezone.utc)
        return _publish(ctx, mode, confirm_team_changes, pr_body, publish_anyway, moment)


def pull(ctx: Context) -> Dict[str, Any]:
    """Fast-forward the app folder to its origin, or say why not (:func:`origin.pull`).

    :class:`PublishBusy` when a check, preview or publish of it is running.
    """
    with _writing(ctx):
        outcome = origin.pull(ctx.project_dir)
        logger.info("ℹ️ team mirror: pull of %s: %s %s", ctx.project, outcome.outcome, outcome.reason)
        return outcome.to_dict()


@contextmanager
def _writing(ctx: Context) -> Iterator[None]:
    """The project's lock for a call that changes something, refused rather than queued behind another."""
    lock = _lock(ctx.project)
    if not lock.acquire(blocking=False):
        raise PublishBusy(f"{ctx.project} is being checked or published already: try again in a moment")
    try:
        yield
    finally:
        forget_status(ctx.project, ctx.status_path)
        lock.release()


def _publish(ctx: Context, mode: str, confirm: bool, pr_body: Optional[str], anyway: str,
             now: datetime) -> Dict[str, Any]:
    prep = _prepare(ctx, "publish")
    if prep.up_to_date:
        return {"result": "up_to_date", "origin": prep.copy.as_dict()}
    identity, identity_error = work_identity(prep.repo)
    if identity_error:
        return {"result": "identity_unknown", "error": identity_error}
    if identity is None:
        return {"result": "no_identity", "error": "set git's global user.name and user.email on this computer"}
    title = _title(now)
    body, _source, result = _draft_and_scan(ctx, prep, "publish", title, (pr_body or "").strip())
    if result.state != scan.CLEAR and not result.allows(anyway):
        logger.warning("⚠️ team mirror: publish of %s stopped by the privacy scan (%s, %d findings)",
                       ctx.project, result.state, len(result.findings))
        return {"result": "blocked", "scan": result.as_dict(), "origin": prep.copy.as_dict(),
                "stale_review": bool(anyway and result.review and anyway != result.review)}
    team = _team_changes(prep)
    if team and not confirm:
        return {"result": "needs_confirmation", "team_changes": team}
    commit = snapshot.make_commit(prep.repo, prep.tree, prep.team_sha, identity, f"{title}\n\n{body}\n")
    remote = forge.remote_of(ctx.link.team_url)
    # The commit keeps two publishes within one second off one branch, where the second push would be refused.
    branch = f"mirror/{now:%Y-%m-%d-%H%M%S}-{commit[:8]}"
    direct = remote.kind == forge.LOCAL and mode == MODE_MERGE
    snapshot.push(prep.repo, ctx.link.team_url, commit, ctx.link.branch if direct else branch)
    if result.findings:  # only an accepted override pushes with findings
        # Recorded at the push, not at the merge: the files are on the team repo from here.
        state.record_override(ctx.project, {"at": _stamp(now), "findings": len(result.findings), "commit": commit},
                              ctx.state_path)
        logger.info("ℹ️ team mirror: publish of %s overrode the privacy scan (%d findings)",
                    ctx.project, len(result.findings))
    # A request that could not be opened raises here, so its commits stay in the next PR text.
    pr = None if remote.kind == forge.LOCAL else forge.open_and_merge(
        remote, branch, ctx.link.branch, title, body, merge=mode == MODE_MERGE)
    state.record_sent(ctx.project, prep.personal_sha, ctx.state_path, commit=commit, tree=prep.tree)
    if direct:
        return _recorded(ctx, prep, commit, now, {"result": "merged", "commit": commit})
    if pr is None:
        return {"result": "branch_pushed", "branch": branch, "commit": commit}
    if not pr.merged:
        return {"result": pr.result, "url": pr.url, "note": pr.note, "branch": branch}
    team_after = snapshot.fetch_team(prep.repo, ctx.link.team_url, ctx.link.branch)
    return _recorded(ctx, prep, team_after, now, {"result": "merged", "url": pr.url, "commit": team_after}, pr.url)


def _recorded(ctx: Context, prep: _Prepared, team_sha: str, now: datetime, out: Dict[str, Any],
              pr_url: str = "") -> Dict[str, Any]:
    state.record_publish(ctx.project, {
        "personal_sha": prep.personal_sha,
        "team_sha": team_sha,
        "published_at": _stamp(now),
        "pr_url": pr_url,
    }, ctx.state_path)
    logger.info("✅ team mirror: published %s (%s)", ctx.project, out["result"])
    return out


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(_STAMP_FORMAT)
