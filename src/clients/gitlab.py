"""Group-wide GitLab reads and writes for the Board tab, via the ``glab`` CLI.

The GitLab counterpart of the full app's ``src/clients/github.py``, with the
same public names so the Board's callers read the same either way: open
issues, open merge requests, today's closed issues and each project's
default-branch pipeline state across every project under the configured
group, behind a module-level cache. **``glab`` is a
subprocess per call and is never invoked on a poll**: :func:`refresh` runs the
reads only when the user asks (or once on a stale Board activation), while
:func:`snapshot` is a pure memory read the 5 s board poll can hit for free.

Every read and write goes through ``glab api`` against the REST v4 API, so
the shapes pinned in the unit fixtures are GitLab's documented JSON rather
than any one ``glab`` subcommand's text output. Where glab runs and which
sign-in it gets is :mod:`src.clients.glab_cli`'s one rule.

Errors degrade, never break the board: a failed refresh keeps the previous
snapshot's data and surfaces ``error`` so the UI can badge it. The cache is
process memory, so a restart starts it at ``fetched_at: None`` ("never
fetched"), which is not "fetched, nothing open".
"""

from __future__ import annotations

import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote

from src.clients import glab_cli
from src.clients.glab_cli import GlabError

logger = logging.getLogger(__name__)

_GLAB_TIMEOUT_SECONDS = 20.0
# GitLab's largest ``per_page``. The reads do not paginate: a full page means
# the group may hold more, and ``refresh`` records that as ``truncated``.
_PAGE = 100


def _api_json(path: str, host: str = "", timeout: float = _GLAB_TIMEOUT_SECONDS) -> Any:
    out = glab_cli.run(["api", path], host=host, timeout=timeout)
    try:
        return json.loads(out or "null")
    except ValueError as exc:
        raise GlabError(f"glab returned unparseable JSON: {exc}") from exc


def _api_list(path: str, host: str = "") -> List[Dict[str, Any]]:
    data = _api_json(path, host)
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def _send(method: str, path: str, payload: Dict[str, Any], host: str = "") -> Dict[str, Any]:
    """One write: the JSON body travels on stdin, never the command line."""
    out = glab_cli.run(
        ["api", path, "--method", method, "--header", "Content-Type: application/json",
         "--input", "-"],
        host=host,
        timeout=_GLAB_TIMEOUT_SECONDS,
        stdin_text=json.dumps(payload),
    )
    try:
        data = json.loads(out or "{}")
    except ValueError as exc:
        raise GlabError(f"glab returned unparseable JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise GlabError(f"glab {method} {path} printed no object")
    return data


def _enc(path: str) -> str:
    """A ``group/sub/project`` path as the one URL-encoded segment the API wants."""
    return quote(path, safe="")


def _project(group: str, repo: str) -> str:
    return _enc(f"{group.strip('/')}/{repo}")


def _repo_name(row: Dict[str, Any]) -> str:
    """Short project name from ``references.full`` (``grp/sub/project#N`` or ``!N``)."""
    full = str((row.get("references") or {}).get("full") or "")
    head = full.split("#", 1)[0].split("!", 1)[0]
    return head.split("/")[-1]


def _labels(row: Dict[str, Any]) -> List[str]:
    # GitLab labels are plain strings (gh gave [{name}]).
    return [str(lab) for lab in (row.get("labels") or []) if lab]


def _norm_issue(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "kind": "issue",
        "repo": _repo_name(row),
        "number": row.get("iid"),
        "title": row.get("title"),
        "url": row.get("web_url"),
        "updated_at": row.get("updated_at"),
        "closed_at": row.get("closed_at"),
        "labels": _labels(row),
    }


def _norm_pr(row: Dict[str, Any]) -> Dict[str, Any]:
    """A merge request in the Board's PR row shape (``kind`` stays ``pr``)."""
    return {
        "kind": "pr",
        "repo": _repo_name(row),
        "number": row.get("iid"),
        "title": row.get("title"),
        "url": row.get("web_url"),
        "source_branch": row.get("source_branch"),
        "updated_at": row.get("updated_at"),
        "is_draft": bool(row.get("draft") or row.get("work_in_progress")),
        "labels": _labels(row),
    }


# The ``/codebase-audit`` ledger label: bookkeeping, not dispatchable work.
_NON_ACTIONABLE_LABELS = {"audit-meta"}


def _is_actionable(labels: Sequence[str]) -> bool:
    return not any(str(lab).lower() in _NON_ACTIONABLE_LABELS for lab in labels)


def group_error(group: str, exc: GlabError, host: str = "") -> GlabError:
    """``exc`` from a ``groups/<group>`` read, in words that say a group is needed.

    A user namespace has no group endpoint, and GitLab answers it with the same
    404 as a group it does not know, so a name without a slash is looked up as a
    user. Any other failure comes back unchanged.
    """
    if "404 group not found" not in str(exc).lower():
        return exc
    name = group.strip("/")
    users: Any = []
    if "/" not in name:
        try:
            users = _api_json(f"users?username={_enc(name)}", host)
        except GlabError as lookup:
            logger.warning("⚠️ glab user lookup for the group setting failed: %s", lookup)
            users = None
    if users == []:
        why = f"no group '{name}' is visible to this sign-in"
    elif isinstance(users, list):
        why = f"'{name}' is a personal (user) namespace"
    else:
        why = f"'{name}' did not read as a group (it may be a personal (user) namespace)"
    return GlabError(f"{why}: the Board needs a GitLab group, set in Settings > GitLab", kind=exc.kind)


def _group_list(group: str, tail: str, host: str) -> List[Dict[str, Any]]:
    """One ``groups/<group>/<tail>`` page."""
    try:
        return _api_list(f"groups/{_enc(group)}/{tail}", host)
    except GlabError as exc:
        raise group_error(group, exc, host) from exc


def _group_issues(group: str, query: str, host: str) -> List[Dict[str, Any]]:
    return _group_list(group, f"issues?{query}&per_page={_PAGE}", host)


def search_open_prs(group: str, host: str = "") -> List[Dict[str, Any]]:
    """Open merge requests across the group, most recently updated first."""
    rows = _group_list(
        group,
        f"merge_requests?state=opened&order_by=updated_at&sort=desc&per_page={_PAGE}",
        host,
    )
    prs = [_norm_pr(r) for r in rows]
    return [p for p in prs if _is_actionable(p["labels"])]


def local_day_window(day: date, tz: Optional[tzinfo] = None) -> Tuple[datetime, datetime]:
    """The first and last second of the local calendar day ``day``, in UTC.

    GitLab stamps in UTC while the owner reads days on this host's clock, so
    the window opens at local midnight and closes one second before the next
    (23 h or 25 h across a DST change). ``tz`` stands in for the host's zone.
    """
    def midnight_utc(d: date) -> datetime:
        return datetime.combine(d, time.min, tzinfo=tz).astimezone(timezone.utc)

    start = midnight_utc(day)
    return start, midnight_utc(day + timedelta(days=1)) - timedelta(seconds=1)


def _stamp(moment: datetime) -> str:
    return quote(moment.isoformat(timespec="seconds").replace("+00:00", "Z"), safe="")


def _parse(raw: Any) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _within(raw: Any, start: datetime, end: datetime) -> bool:
    moment = _parse(raw)
    return moment is not None and start <= moment <= end


# GitLab's default closing pattern ("Closes #N", "Fixes #N", "Resolves #N");
# "Part of #N" does not close.
_CLOSES = re.compile(
    r"\b(?:close[sd]?|closing|fix(?:e[sd]|ing)?|resolv(?:e[sd]?|ing)|implement(?:s|ed|ing)?)\b:?\s+#(\d+)",
    re.IGNORECASE,
)
_VISUAL_PROOF = re.compile(r"\bVISUAL_PROOF=([A-Za-z/]+)")


def search_merged_on(
    group: str, day: date, tz: Optional[tzinfo] = None, host: str = ""
) -> Dict[Tuple[str, int], Dict[str, Any]]:
    """The MR that closed each issue, for MRs merged on the local day ``day``.

    Keyed ``(repo, issue iid)``; the value carries ``pr`` (the MR iid),
    ``pr_url`` and the MR description's ``VISUAL_PROOF=`` state (``None`` when
    it has none). The group endpoint filters on update time, so merge time is
    checked here. Where two MRs close one issue the later one wins.
    """
    start, end = local_day_window(day, tz)
    rows = _group_list(
        group,
        f"merge_requests?state=merged&updated_after={_stamp(start)}&per_page={_PAGE}",
        host,
    )
    closers: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for row in rows:
        number = row.get("iid")
        if not isinstance(number, int) or not _within(row.get("merged_at"), start, end):
            continue
        body = str(row.get("description") or "")
        state = _VISUAL_PROOF.search(body)
        for issue in _CLOSES.findall(body):
            key = (_repo_name(row), int(issue))
            if key not in closers or number > closers[key]["pr"]:
                closers[key] = {
                    "pr": number, "pr_url": str(row.get("web_url") or ""),
                    "visual_proof": state.group(1).lower() if state else None,
                }
    return closers


def search_done_on(
    group: str, day: date, tz: Optional[tzinfo] = None, host: str = ""
) -> List[Dict[str, Any]]:
    """Issues closed on the local day ``day``, latest close first.

    Group issues have no ``closed_after`` filter, so the read asks for issues
    updated since the day began and keeps those whose ``closed_at`` falls in
    the day. Each row carries the MR that closed it, from one more read over
    the same window; a failed MR read leaves the cards without one. GitLab
    records no close reason, so ``not_planned`` is always ``False``.
    """
    start, end = local_day_window(day, tz)
    closed = _group_issues(group, f"state=closed&updated_after={_stamp(start)}", host)
    try:
        closers = search_merged_on(group, day, tz, host)
    except GlabError as exc:
        logger.warning("⚠️ glab merged-MR read for %s failed: %s", day.isoformat(), exc)
        closers = {}
    done: List[Dict[str, Any]] = []
    for issue in map(_norm_issue, closed):
        if not (_is_actionable(issue["labels"]) and _within(issue["closed_at"], start, end)):
            continue
        closer = closers.get((issue["repo"], int(issue["number"] or 0))) or {}
        done.append({
            **issue, "state": "closed", "labels": [],
            "pr": closer.get("pr"), "pr_url": closer.get("pr_url", ""),
            "visual_proof": closer.get("visual_proof"), "not_planned": False,
        })
    done.sort(key=lambda item: str(item.get("closed_at") or ""), reverse=True)
    return done


def search_done_today(group: str, host: str = "") -> List[Dict[str, Any]]:
    """Issues closed since local midnight today."""
    return search_done_on(group, date.today(), host=host)


def project_history(path: str, since: datetime, host: str = "") -> Dict[str, Any]:
    """When one project's merge requests merged and issues opened and closed, since ``since``.

    ``path`` is the project's full path (``group/sub/project``). Returns UTC
    stamps under ``merged``, ``opened`` and ``closed`` and ``truncated``, the
    names of the reads that came back as a full page of 100: the read does not
    paginate, so such a read may be missing its older rows. The filters are the
    ones a live read showed GitLab honours: ``merged_after`` on merge requests
    and ``created_after`` on issues. ``closed_after`` is accepted on issues but
    ignored, so closed issues are asked for by ``updated_after`` and kept when
    their own ``closed_at`` is not before ``since``. Issues carrying a
    non-actionable label (the audit ledger) are not work and are left out.
    """
    base = f"projects/{_enc(path.strip('/'))}"
    after = _stamp(since)
    reads = {
        "merged": f"{base}/merge_requests?state=merged&merged_after={after}&per_page={_PAGE}",
        "opened": f"{base}/issues?created_after={after}&per_page={_PAGE}",
        "closed": f"{base}/issues?state=closed&updated_after={after}&per_page={_PAGE}",
    }
    rows = {name: _api_list(query, host) for name, query in reads.items()}

    def stamps(name: str, field: str) -> List[str]:
        kept = []
        for row in rows[name]:
            moment = _parse(row.get(field))
            if moment is None or moment < since or not _is_actionable(_labels(row)):
                continue
            kept.append(moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"))
        return kept

    return {
        "merged": stamps("merged", "merged_at"),
        "opened": stamps("opened", "created_at"),
        "closed": stamps("closed", "closed_at"),
        "truncated": [name for name, found in rows.items() if len(found) >= _PAGE],
    }


# ------------------------------------------------------------------ writes

def _my_user_id(host: str) -> Optional[int]:
    me = _api_json("user", host)
    uid = me.get("id") if isinstance(me, dict) else None
    return uid if isinstance(uid, int) else None


def create_issue(group: str, repo: str, title: str, body: str, host: str = "",
                 labels: Sequence[str] = ()) -> str:
    """File one issue on ``group/repo`` assigned to the signed-in user; returns its URL.

    GitLab creates any of ``labels`` the project does not have yet.
    """
    payload: Dict[str, Any] = {"title": title, "description": body}
    if labels:
        payload["labels"] = ",".join(labels)
    uid = _my_user_id(host)
    if uid is not None:
        payload["assignee_ids"] = [uid]
    created = _send("POST", f"projects/{_project(group, repo)}/issues", payload, host)
    url = str(created.get("web_url") or "")
    if not url:
        raise GlabError("glab issue create returned no issue URL")
    return url


def open_issue_titled(group: str, repo: str, title: str, host: str = "") -> Optional[str]:
    """The URL of an open issue on ``group/repo`` with exactly ``title``, else None.

    :class:`GlabError` when that could not be established, so a caller never files blind.
    """
    rows = _api_json(f"projects/{_project(group, repo)}/issues?state=opened&in=title"
                     f"&search={quote(title, safe='')}&per_page={_PAGE}", host)
    if not isinstance(rows, list):
        raise GlabError("glab issue search printed no list")
    for row in rows:
        if isinstance(row, dict) and row.get("title") == title and row.get("web_url"):
            return str(row["web_url"])
    if len(rows) >= _PAGE:
        raise GlabError("the issue search filled a page, so an open one could not be ruled out")
    return None


# GitLab's web URL for an issue ends in ``issues`` or, on newer versions, ``work_items``.
_ISSUE_URL_NUMBER = re.compile(r"/-/(?:issues|work_items)/(\d+)/?$")


def issue_number_from_url(url: str) -> Optional[int]:
    """The issue number at the end of a :func:`create_issue` URL; ``None`` when it names none."""
    match = _ISSUE_URL_NUMBER.search(url.strip())
    return int(match.group(1)) if match else None


def _issue(group: str, repo: str, number: int, host: str, timeout: float) -> Dict[str, Any]:
    data = _api_json(
        f"projects/{_project(group, repo)}/issues/{int(number)}", host, timeout=timeout,
    )
    if not isinstance(data, dict):
        raise GlabError("glab issue read printed no object")
    return data


def issue_body(group: str, repo: str, number: int, host: str = "") -> str:
    """The description of ``group/repo#number``; :class:`GlabError` when it did not read."""
    return str(_issue(group, repo, number, host, _GLAB_TIMEOUT_SECONDS).get("description") or "")


def _diff_size(diffs: Sequence[Dict[str, Any]]) -> Tuple[int, int]:
    """Added and removed lines across a merge request's file diffs (unified diff text)."""
    added = removed = 0
    for row in diffs:
        for line in str(row.get("diff") or "").splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                added += 1
            elif line.startswith("-") and not line.startswith("---"):
                removed += 1
    return added, removed


def mr_facts(group: str, repo: str, number: int, host: str = "") -> Dict[str, Any]:
    """``additions``, ``deletions`` and ``body`` of merge request ``group/repo!number``.

    :class:`GlabError` when the MR itself did not read. GitLab's MR object
    carries no line counts, so they are summed from its ``/diffs`` page; a
    diff read that fails, or a page that fills (more files than it shows),
    leaves both ``None`` (size unknown) rather than a short count.
    """
    project = _project(group, repo)
    mr = _api_json(f"projects/{project}/merge_requests/{int(number)}", host)
    if not isinstance(mr, dict):
        raise GlabError("glab merge request read printed no object")
    additions: Optional[int] = None
    deletions: Optional[int] = None
    try:
        diffs = _api_list(f"projects/{project}/merge_requests/{int(number)}/diffs?per_page={_PAGE}", host)
    except GlabError as exc:
        logger.warning("⚠️ glab diff read for %s!%s failed: %s", repo, number, exc)
    else:
        if len(diffs) < _PAGE:
            additions, deletions = _diff_size(diffs)
    return {"additions": additions, "deletions": deletions, "body": str(mr.get("description") or "")}


def issue_title(
    group: str, repo: str, number: int, *, timeout: float = 4.0, host: str = ""
) -> str:
    """The title of issue ``group/repo#number``; :class:`GlabError` when it did not read."""
    return str(_issue(group, repo, number, host, timeout).get("title") or "").strip()


def comment_issue(group: str, repo: str, number: int, body: str, host: str = "") -> None:
    """Post one note on ``group/repo#number``; the body travels on stdin."""
    _send("POST", f"projects/{_project(group, repo)}/issues/{int(number)}/notes",
          {"body": body}, host)


# ------------------------------------------------------------------ pipelines

CI_RED = "red"
CI_GREEN = "green"
CI_UNKNOWN = "unknown"
#: The read worked and there is nothing to say: no pipeline, or none finished yet.
CI_NONE = "none"

# GitLab's pipeline ``status``. A pipeline that has not finished, or that was
# cancelled or skipped, says nothing about the branch, so the read looks past it.
_PIPELINE_RED = frozenset({"failed"})
_PIPELINE_GREEN = frozenset({"success"})
# Enough history to find the latest finished pipeline and the start of a red streak.
_PIPELINES_PER_PAGE = 20
# A few ``glab`` calls in flight keep a sweep of a few dozen projects short.
_CI_WORKERS = 4


def classify_pipelines(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """One project's CI state from its default-branch pipelines, newest first.

    ``red`` when the latest finished pipeline failed (``red_since`` is the
    creation time of the oldest failure in its unbroken streak), ``green``
    when it did not, ``none`` when no pipeline has finished.
    """
    finished = [r for r in rows if r.get("status") in _PIPELINE_RED | _PIPELINE_GREEN]
    if not finished:
        return {"state": CI_NONE, "reason": ""}
    latest = finished[0]
    if latest.get("status") not in _PIPELINE_RED:
        return {"state": CI_GREEN, "reason": ""}
    streak_start = latest
    for row in finished[1:]:
        if row.get("status") not in _PIPELINE_RED:
            break
        streak_start = row
    return {
        "state": CI_RED, "reason": "", "pipeline_id": latest.get("id"),
        "pipeline_url": latest.get("web_url"), "sha": latest.get("sha"),
        "red_since": streak_start.get("created_at"),
    }


def _project_ci(project: Dict[str, Any], host: str) -> Dict[str, Any]:
    """One project's CI state; every failure is an ``unknown`` with its reason.

    The default branch is named from the project row, never guessed: a ref
    GitLab does not know answers ``[]``, which would read as "no pipelines".
    """
    branch = str(project.get("default_branch") or "")
    base = {"repo": str(project.get("path") or project.get("name") or "?"), "branch": branch}
    if not branch:
        return {**base, "state": CI_UNKNOWN, "reason": "default branch not named"}
    try:
        rows = _api_json(
            f"projects/{project['id']}/pipelines?ref={_enc(branch)}"
            f"&order_by=id&sort=desc&per_page={_PIPELINES_PER_PAGE}",
            host,
        )
    except GlabError as exc:
        return {**base, "state": CI_UNKNOWN, "reason": str(exc)}
    if not isinstance(rows, list):
        return {**base, "state": CI_UNKNOWN, "reason": "pipelines read printed no list"}
    return {**base, **classify_pipelines([r for r in rows if isinstance(r, dict)])}


def read_pipelines(group: str, host: str = "") -> Dict[str, Any]:
    """Every live project's default-branch CI state, keyed by full project path.

    One project-list call plus one bounded pipelines call per project. A
    project whose pipelines cannot be read is ``unknown``, never green; a
    project-list failure raises :class:`GlabError`. A project with CI switched
    off is left out: it has no pipelines to read. ``paths`` names every listed
    project, CI or not, for :func:`membership`.
    """
    rows = _group_list(group, f"projects?include_subgroups=true&archived=false&per_page={_PAGE}", host)
    projects = [
        r for r in rows
        if isinstance(r.get("id"), int) and r.get("builds_access_level") != "disabled"
    ]
    with ThreadPoolExecutor(max_workers=_CI_WORKERS, thread_name_prefix="glab-ci") as pool:
        states = list(pool.map(lambda r: _project_ci(r, host), projects))
    keyed = {
        str(p.get("path_with_namespace") or s["repo"]): s for p, s in zip(projects, states, strict=True)
    }
    return {
        "projects": keyed, "truncated": len(rows) >= _PAGE,
        "paths": [str(r["path"]).lower() for r in rows if r.get("path")],
    }


def _empty_ci() -> Dict[str, Any]:
    return {"fetched_at": None, "projects": {}, "truncated": False, "error": None}


def _refresh_ci(group: str, host: str, fetched_at: str, previous: Dict[str, Any]) -> Dict[str, Any]:
    """The new CI snapshot; a failed read never fails the refresh around it.

    When the project list cannot be read, every project last known is turned
    ``unknown``: an old red or green is not carried forward as current.
    """
    try:
        return {**read_pipelines(group, host), "fetched_at": fetched_at, "error": None}
    except GlabError as exc:
        reason, level = str(exc), logging.WARNING
    except Exception as exc:
        reason, level = f"{type(exc).__name__}: {exc}", logging.ERROR
    logger.log(level, "⚠️ glab pipeline read failed: %s", reason)
    projects = {
        key: {**state, "state": CI_UNKNOWN, "reason": reason}
        for key, state in (previous.get("projects") or {}).items()
    }
    return {**previous, "projects": projects, "error": reason}


# ------------------------------------------------------------------ group membership

def _members(group: str, host: str, ci: Dict[str, Any]) -> Dict[str, Any]:
    """The group's project list out of a CI read; ``gap`` says why it proves nothing.

    A failed read, and a list with no project in it, cannot say a repo is outside.
    """
    paths = ci.pop("paths", None) or []
    gap = "failed" if ci["error"] else "" if paths else "empty"
    return {
        "group": group, "host": host, "paths": frozenset(paths),
        "truncated": ci["truncated"], "gap": gap,
    }


def membership(group: str, host: str = "") -> Callable[[str], Union[bool, str]]:
    """``repo -> True`` (a project of ``group``), ``False`` (not one) or why not known.

    A memory read of the last refresh's project list. The reason is ``loading``
    (no refresh has finished since the start), ``failed``, ``empty``, ``full``
    (not on a list that filled a page and may be missing projects), ``unread``
    (the last refresh was of another group or host) or ``no-group``.
    """
    group = (group or "").strip()
    snap = snapshot()
    members = snap["members"]
    if not group:
        why = "no-group"
    elif members and (members["group"], members["host"]) == (group, host):
        why = members["gap"]
    elif snap["error"]:
        why = "failed"
    else:
        why = "loading" if snap["fetched_at"] is None else "unread"
    if why:
        return lambda repo: why

    def check(repo: str) -> Union[bool, str]:
        if repo.lower() in members["paths"]:
            return True
        return "full" if members["truncated"] else False

    return check


# ------------------------------------------------------------------ cache

_lock = threading.Lock()
_cache: Dict[str, Any] = {
    "fetched_at": None, "issues": [], "records": [], "truncated": False,
    "prs": [], "done": [], "ci": _empty_ci(), "members": None, "error": None,
}

def snapshot() -> Dict[str, Any]:
    """The cached GitLab view: a pure memory read, safe on every poll."""
    with _lock:
        return dict(_cache)


def refresh(group: str, host: str = "") -> Dict[str, Any]:
    """Run the ``glab`` reads now and replace the cache.

    Subprocess-heavy, so callers invoke it on explicit demand only, never on
    a poll. On failure the previous data is kept and only ``error`` changes.
    An empty ``group`` never touches a subprocess: the snapshot carries a
    configuration hint as its ``error``.
    """
    group = (group or "").strip()
    if not group:
        return _record_error("set gitlab_group in Settings")
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    try:
        rows = [
            _norm_issue(r) for r in _group_issues(
                group, "state=opened&order_by=updated_at&sort=desc", host)
        ]
        issues = [i for i in rows if _is_actionable(i["labels"])]
        records = [i for i in rows if not _is_actionable(i["labels"])]
        prs = search_open_prs(group, host)
        done = search_done_today(group, host)
        ci = _refresh_ci(group, host, fetched_at, snapshot()["ci"])
        members = _members(group, host, ci)
    except GlabError as exc:
        logger.warning("⚠️ glab refresh failed: %s", exc)
        return _record_error(str(exc))
    except Exception as exc:
        logger.exception("❌ glab refresh failed unexpectedly")
        return _record_error(f"refresh failed unexpectedly: {type(exc).__name__}: {exc}")
    with _lock:
        _cache.update(
            fetched_at=fetched_at, issues=issues, records=records,
            truncated=len(rows) >= _PAGE, prs=prs, done=done, ci=ci, members=members, error=None,
        )
        logger.info(
            "✅ glab refresh: %d open issues (%d records), %d MRs, %d done today, "
            "%d projects with a pipeline read",
            len(rows), len(records), len(prs), len(done), len(ci["projects"]),
        )
        return dict(_cache)


def _record_error(error: str) -> Dict[str, Any]:
    """Keep the previous data, surface ``error`` to every later reader."""
    with _lock:
        _cache["error"] = error
        return dict(_cache)


def reset_cache() -> None:
    """Test helper: restore the pristine empty cache."""
    with _lock:
        _cache.update(
            fetched_at=None, issues=[], records=[], truncated=False, prs=[], done=[],
            ci=_empty_ci(), members=None, error=None,
        )
