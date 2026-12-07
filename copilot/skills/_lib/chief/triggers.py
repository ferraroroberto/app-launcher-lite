"""The drain's queue triggers: a label, a red default-branch pipeline and a schedule.

Lite: fleet-config's `chief/triggers.py` with the forge seams changed. Issues and
pipelines are read through `glab` (`owner_check/github.py`'s `_json`), the owner is
the GitLab user `glab` is signed in as, and a red pipeline is one stream per
project (GitLab has no workflow name to split it by).

Each trigger adds rows to the chief's plan queue and nothing else. Dispatch keeps
every rail it has (worker cap, one lane per repo, owner-check labels, the issue's live
state). Each trigger runs only behind `auto_drain` and its own switch in
`/api/board/chief/settings`, and only when that switch is a literal `true`:

- **label** (`trigger_label`): an open issue carrying `trigger_label_name`.
- **ci** (`trigger_ci`): the latest finished pipeline on a project's default branch is
  red, when the project has no open `ci-red-main` issue and no red row in the plan. The
  drain opens one such issue per red streak (public-safe text: the branch and the
  pipeline link only) and queues it. Pipelines are read at most every `CI_READ_EVERY`;
  the time sits in the ledger.
- **schedule** (`trigger_schedule`): each `{every, at, ref, brief}` entry in
  `trigger_schedules` whose local time fell after the previous schedule pass. Each due
  time is one event. The first pass after the switch turns on only records the time,
  so nothing is backfilled.

An issue queued by a label or a schedule must be authored by the owner, so a stranger's
text never becomes a lane's instructions. It must also carry no owner-check label. Every
event gets an id in the drain ledger's `events` mapping, so a row the chief or owner
removed is never re-added by the same event. An unreadable switch, setting, owner or
source prints its reason and queues nothing.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import chief_plan
from active_issue import _iso_z
from owner_check import github as forge

# The run kind a label or schedule row is briefed with (drain_run_issue.md).
ISSUE_KIND = "issue"
# A default-branch pipeline that turned red (drain_run_ci_run.md).
CI_RUN_KIND = "ci-run"
CI_RED_LABEL = "ci-red-main"
CI_RED_COLOR = "#B60205"
SWITCHES = (("label", "trigger_label"), ("ci", "trigger_ci"), ("schedule", "trigger_schedule"))
# The CI read costs two `glab` calls per fleet project, and the drain runs every chief turn.
CI_READ_EVERY = timedelta(minutes=15)
# Pipelines read per project: enough to find the last green one behind a short red streak.
CI_RUN_LIMIT = 30
RED_STATUSES = frozenset({"failed"})
GREEN_STATUSES = frozenset({"success"})
# A drain that was off for a month queues each entry once, not once per missed day.
SCHEDULE_LOOKBACK_DAYS = 8
# A schedule event can never come round again once the pass time is past it.
EVENT_KEEP = timedelta(days=30)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
EXCLUDED_LABELS = frozenset({"needs-owner", "needs-validation", "audit-meta"})

MARK_SCHEDULE = "schedule_pass"
MARK_CI = "ci_read"

_HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_REF = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)#([1-9][0-9]*)")


@dataclass
class Picked:
    """What the triggers decided this pass: rows to add, refs left out, and ledger changes."""
    adds: List[Dict[str, Any]] = field(default_factory=list)
    skips: List[Tuple[str, str]] = field(default_factory=list)
    lines: List[str] = field(default_factory=list)
    events: Dict[str, Dict[str, str]] = field(default_factory=dict)
    marks: Dict[str, str] = field(default_factory=dict)


# ---- pure decisions -------------------------------------------------------------

def settings_switch(reply: Any, key: str, prefix: str) -> Optional[str]:
    """None when the switch is on, else the `<prefix>=off` line. Unknown is never on."""
    settings = reply.get("settings") if isinstance(reply, dict) else None
    if not isinstance(settings, dict):
        return f"{prefix}=off reason=settings-unreadable"
    if key not in settings:
        return f"{prefix}=off reason=setting-missing"
    value = settings[key]
    if value is True:
        return None
    if value is False:
        return f"{prefix}=off reason=switch-off"
    return f"{prefix}=off reason=setting-not-boolean value={json.dumps(value)}"


def _labels(issue: Dict[str, Any]) -> Set[str]:
    return {(label.get("name") or "").lower() for label in issue.get("labels") or []}


def _ref(issue: Dict[str, Any]) -> str:
    return f"{(issue.get('repository') or {}).get('name') or ''}#{issue.get('number')}"


def eligibility(issue: Dict[str, Any], owner: str) -> Optional[str]:
    """Why a label or schedule issue may not be queued (the `reason=` text); None when it may."""
    login = ((issue.get("author") or {}).get("login") or "").lower()
    if not login:
        return "author-unknown"
    if login != owner.lower():
        return "not-owner-authored"
    excluded = _labels(issue) & EXCLUDED_LABELS
    if excluded:
        return "label-" + sorted(excluded)[0]
    return None


def clean_title(title: str, fallback: str) -> str:
    """An issue title as one plan line: whitespace flattened, `fallback` when empty, plan-length capped."""
    return (re.sub(r"\s+", " ", title or "").strip() or fallback)[: chief_plan.MAX_TEXT]


def _add(issue: Dict[str, Any], trigger: str, kind: str, brief: str = "") -> Dict[str, Any]:
    add: Dict[str, Any] = {"ref": _ref(issue), "kind": kind, "model": None, "trigger": trigger,
                           "title": clean_title(issue.get("title") or "", trigger)}
    if brief:
        add["brief"] = brief
    return add


def _gate(issue: Dict[str, Any], owner: str, event: str, taken: Set[str], seen: Set[str]) -> Optional[str]:
    """The shared checks of a label or schedule issue, cheapest first; None means queue it."""
    reason = eligibility(issue, owner)
    if reason:
        return reason
    if _ref(issue).lower() in taken:
        return "in-plan"
    if event in seen:
        return "removed-from-plan"
    return None


def select_label(issues: Iterable[Dict[str, Any]], name: str, owner: str, taken: Set[str], seen: Set[str],
                 picked: Picked, stamp: str) -> None:
    """Queue each open issue carrying the trigger label; event `label:<ref>`."""
    wanted = name.lower()
    for issue in issues:
        if wanted not in _labels(issue):
            continue
        ref = _ref(issue)
        event = f"label:{ref.lower()}"
        reason = _gate(issue, owner, event, taken, seen)
        if reason:
            picked.skips.append((ref, f"{reason} trigger=label"))
            continue
        picked.adds.append(_add(issue, "label", ISSUE_KIND))
        picked.events[event] = {"ref": ref, "at": stamp}
        taken.add(ref.lower())


def due_times(entry: Dict[str, str], since: datetime, now: datetime) -> List[datetime]:
    """Each local time `entry` fell due in `(since, now]`, oldest first, within the lookback."""
    match = _HHMM.fullmatch(entry.get("at") or "")
    every = (entry.get("every") or "").lower()
    if not match or (every != "daily" and every not in WEEKDAYS):
        raise ValueError(f"schedule entry {entry!r} needs every daily|mon..sun and at HH:MM")
    local_now = now.astimezone()
    start = max(since.astimezone().date(), local_now.date() - timedelta(days=SCHEDULE_LOOKBACK_DAYS))
    found = []
    day: date = start
    while day <= local_now.date():
        if every == "daily" or WEEKDAYS[day.weekday()] == every:
            moment = datetime(day.year, day.month, day.day, int(match.group(1)), int(match.group(2))).astimezone()
            if since < moment <= now:
                found.append(moment)
        day += timedelta(days=1)
    return found


def select_schedule(entries: Any, open_issues: Dict[str, Dict[str, Any]], unread_repos: Set[str], owner: str,
                    since: Optional[datetime], now: datetime, taken: Set[str], seen: Set[str],
                    picked: Picked) -> None:
    """Queue each entry that fell due since the last schedule pass; event `schedule:<ref>:<local time>`.

    `since` None is the first pass with the switch on: it only records the time.
    """
    picked.marks[MARK_SCHEDULE] = _iso_z(now)
    if since is None:
        picked.lines.append("DRAIN_TRIGGER_SCHEDULE=armed reason=first-pass")
        return
    if not isinstance(entries, list):
        picked.lines.append("DRAIN_TRIGGER_SCHEDULE=off reason=schedules-unreadable")
        return
    for entry in entries:
        ref = entry.get("ref") if isinstance(entry, dict) else None
        match = _REF.fullmatch(ref) if isinstance(ref, str) else None
        try:
            moments = due_times(entry, since, now) if match else None
        except ValueError:
            moments = None
        if moments is None:
            picked.skips.append((str(ref or "schedule"), "entry-unreadable trigger=schedule"))
            continue
        if not moments:
            continue
        events = [f"schedule:{ref.lower()}:{moment.strftime('%Y-%m-%dT%H:%M')}" for moment in moments]
        issue = open_issues.get(ref.lower())
        if issue is None:
            reason = "fetch-error" if match.group(1).lower() in unread_repos else "issue-not-open"
            picked.skips.append((ref, f"{reason} trigger=schedule"))
            continue
        fresh = [event for event in events if event not in seen]
        reason = _gate(issue, owner, fresh[-1] if fresh else events[-1], taken, seen)
        if reason:
            picked.skips.append((ref, f"{reason} trigger=schedule"))
            continue
        brief = entry.get("brief") if isinstance(entry.get("brief"), str) else ""
        picked.adds.append(_add(issue, "schedule", ISSUE_KIND, brief.strip()))
        for event in fresh:
            picked.events[event] = {"ref": _ref(issue), "at": picked.marks[MARK_SCHEDULE]}
        taken.add(ref.lower())


def red_streak(runs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The first red pipeline of the current red streak (newest-first input), or None when it is not red.

    The newest finished pipeline decides: a canceled, skipped or still-running one neither
    ends nor starts a streak. A streak older than the pipelines read starts at the oldest
    red one read.
    """
    first: Optional[Dict[str, Any]] = None
    latest: Optional[str] = None
    for run in runs:
        status = run.get("status")
        if status not in RED_STATUSES | GREEN_STATUSES:
            continue
        latest = latest or status
        if status in GREEN_STATUSES:
            break
        first = run
    if first is None or latest not in RED_STATUSES:
        return None
    return {"run_id": first.get("id"), "url": first.get("web_url") or ""}


def red_issue_text(branch: str, streak: Dict[str, Any]) -> Tuple[str, str]:
    """`(title, body)` for the issue drain opens; public-safe: the branch and GitLab's own pipeline link."""
    title = f"{branch} is red: pipeline {streak['run_id']}"[:200]
    body = (f"The latest pipeline on `{branch}` is red.\n\n"
            f"First failing pipeline of this streak: {streak['url'] or streak['run_id']}\n\n"
            "Opened by the chief's drain (red-CI trigger) so a lane can fix it. "
            "Close it once the next pipeline on this branch passes.\n")
    return title, body


# ---- `glab` readers (tests replace them) -------------------------------------------

def signed_in_user() -> str:
    """The GitLab login `glab` is signed in as, the owner of every label or schedule issue; raises when unread."""
    data = forge._json(["api", "user"])
    login = data.get("username") if isinstance(data, dict) else None
    if not isinstance(login, str) or not login.strip():
        raise forge.GhError("glab api user gave no username")
    return login.strip()


def _project_path(repo: str) -> str:
    return forge._api(repo, "").rstrip("/")


def list_repo_branches() -> Tuple[Dict[str, str], Dict[str, str]]:
    """`({repo: default branch}, {repo: why unread})` for the fleet's projects; raises when the fleet is unlisted."""
    branches: Dict[str, str] = {}
    unread: Dict[str, str] = {}
    for repo in forge.fleet_repo_names():
        try:
            project = forge._json(["api", _project_path(repo)])
        except forge.GhError as exc:
            unread[repo] = (str(exc).splitlines() or ["glab api failed"])[0]
            continue
        if isinstance(project, dict) and not project.get("archived"):
            branches[repo] = str(project.get("default_branch") or "")
    return branches, unread


def fetch_runs(repo: str, branch: str) -> List[Dict[str, Any]]:
    """The newest pipelines on `branch`, newest first; raises on a failed read."""
    path = forge._api(repo, f"pipelines?ref={urllib.parse.quote(branch, safe='')}&per_page={CI_RUN_LIMIT}")
    rows = forge._json(["api", path])
    if not isinstance(rows, list):
        raise forge.GhError("glab api pipelines output was not a list")
    return [row for row in rows if isinstance(row, dict)]


def open_red_issue(repo: str, branch: str, streak: Dict[str, Any]) -> Dict[str, Any]:
    """Open the red-CI issue as the signed-in user; returns it shaped as the issue fetch does.

    The label is created first when missing, so the issue is found by it next pass.
    """
    title, body = red_issue_text(branch, streak)
    try:
        forge._glab(["api", "--method", "POST", forge._api(repo, "labels"), "-f", f"name={CI_RED_LABEL}",
                     "-f", f"color={CI_RED_COLOR}", "-f", "description=The default branch's pipeline is red"])
    except forge.GhError as exc:
        if "already exists" not in str(exc).lower():
            raise
    created = forge._json(["api", "--method", "POST", forge._api(repo, "issues"), "-f", f"title={title}",
                           "-f", f"description={body}", "-f", f"labels={CI_RED_LABEL}"])
    number = created.get("iid") if isinstance(created, dict) else None
    if not isinstance(number, int):
        raise forge.GhError("glab issue create gave no issue number")
    return {"number": number, "title": title, "repository": {"name": repo}}


# ---- the CI pass ----------------------------------------------------------------

def _red_repos(open_issues: Dict[str, Dict[str, Any]], taken_kinds: Dict[str, str]) -> Set[str]:
    """Repos that already have an open `ci-red-main` issue or a red row in the plan, lowercased."""
    repos = {ref.split("#")[0] for ref, issue in open_issues.items() if CI_RED_LABEL in _labels(issue)}
    repos.update(ref.split("#")[0] for ref, kind in taken_kinds.items() if kind == CI_RUN_KIND)
    return repos


def select_ci(open_issues: Dict[str, Dict[str, Any]], taken_kinds: Dict[str, str], seen: Set[str],
              last_read: Optional[datetime], now: datetime, dry_run: bool, picked: Picked,
              list_repos: Optional[Callable[[], Tuple[Dict[str, str], Dict[str, str]]]] = None,
              runs_of: Optional[Callable[[str, str], List[Dict[str, Any]]]] = None,
              open_issue: Optional[Callable[[str, str, Dict[str, Any]], Dict[str, Any]]] = None) -> None:
    """Open and queue one red-CI issue per new red streak, reading CI at most every `CI_READ_EVERY`.

    A project whose pipelines cannot be read queues nothing and says so; it is never green.
    """
    if last_read is not None and now - last_read < CI_READ_EVERY:
        wait = int((CI_READ_EVERY - (now - last_read)).total_seconds())
        picked.lines.append(f"DRAIN_TRIGGER_CI=waiting reason=read-recently next_read_in={wait}s")
        return
    try:
        branches, unread = (list_repos or list_repo_branches)()
    except (forge.GhError, ValueError, OSError) as exc:
        picked.lines.append(f"DRAIN_TRIGGER_CI=unknown reason=repos-unreadable ({exc})")
        return
    if not dry_run:
        picked.marks[MARK_CI] = _iso_z(now)
    for repo, why in sorted(unread.items()):
        picked.skips.append((repo, f"ci-unreadable ({why}) trigger=ci"))
    red = _red_repos(open_issues, taken_kinds)
    for repo, branch in sorted(branches.items()):
        if not branch:
            picked.skips.append((repo, "ci-unreadable (no default branch) trigger=ci"))
            continue
        try:
            streak = red_streak((runs_of or fetch_runs)(repo, branch))
        except (forge.GhError, ValueError, OSError) as exc:
            picked.skips.append((repo, f"ci-unreadable ({exc}) trigger=ci"))
            continue
        if streak is None:
            continue
        event = f"ci:{repo.lower()}:{streak['run_id']}"
        if event in seen:
            reason = "removed-from-plan"
        elif repo.lower() in red:
            reason = "red-main-open"
        else:
            reason = None
        if reason:
            picked.skips.append((repo, f"{reason} trigger=ci"))
            continue
        if dry_run:
            picked.lines.append(f"DRAIN_WOULD_OPEN={repo} pipeline={streak['run_id']}")
            red.add(repo.lower())
            continue
        try:
            issue = (open_issue or open_red_issue)(repo, branch, streak)
        except (forge.GhError, ValueError, OSError) as exc:
            picked.skips.append((repo, f"ci-issue-open-failed ({exc}) trigger=ci"))
            continue
        picked.lines.append(f"DRAIN_OPENED={_ref(issue)} pipeline={streak['run_id']}")
        picked.adds.append(_add(issue, "ci", CI_RUN_KIND))
        picked.events[event] = {"ref": _ref(issue), "at": _iso_z(now)}
        red.add(repo.lower())


# ---- the entry point -------------------------------------------------------------

def _mark(marks: Dict[str, Any], key: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(marks[key]).replace("Z", "+00:00"))
    except (KeyError, ValueError, TypeError):
        return None


def collect(settings: Any, issues: List[Dict[str, Any]], unread_repos: Set[str],
            taken_kinds: Dict[str, str], ledger_doc: Dict[str, Any], now: datetime, dry_run: bool,
            owner_of: Optional[Callable[[], str]] = None) -> Picked:
    """Run every switched-on trigger once. `taken_kinds` maps each lowercased ref already in the
    plan or added this pass to its ledger kind (empty when drain never queued it). The owner is
    read once, and only when the label or schedule trigger is on."""
    picked = Picked()
    reply = {"settings": settings} if isinstance(settings, dict) else None
    seen = set(ledger_doc.get("events") or {})
    marks = ledger_doc.get("marks") or {}
    taken = set(taken_kinds)
    open_issues = {_ref(issue).lower(): issue for issue in issues}
    stamp = _iso_z(now)
    owner: List[Any] = []  # the login, or the error that stopped the read
    for name, key in SWITCHES:
        prefix = f"DRAIN_TRIGGER_{name.upper()}"
        off = settings_switch(reply, key, prefix)
        if off is not None:
            if not off.endswith("reason=switch-off"):
                picked.lines.append(off)
            continue
        if name == "ci":
            select_ci(open_issues, taken_kinds, seen, _mark(marks, MARK_CI), now, dry_run, picked)
            continue
        if not owner:
            try:
                owner.append((owner_of or signed_in_user)())
            except (forge.GhError, ValueError, OSError) as exc:
                owner.append(exc)
        if not isinstance(owner[0], str):
            picked.lines.append(f"{prefix}=unknown reason=owner-unreadable ({owner[0]})")
            continue
        if name == "label":
            label = settings.get("trigger_label_name")
            if not isinstance(label, str) or not label.strip():
                picked.lines.append(f"{prefix}=off reason=label-name-unreadable")
                continue
            select_label(issues, label.strip(), owner[0], taken, seen, picked, stamp)
        else:
            select_schedule(settings.get("trigger_schedules"), open_issues, unread_repos, owner[0],
                            _mark(marks, MARK_SCHEDULE), now, taken, seen, picked)
    return picked


def merge_events(events: Dict[str, Any], new: Dict[str, Dict[str, str]], now: datetime) -> Dict[str, Any]:
    """`events` plus `new`, without schedule events past `EVENT_KEEP` (their time can never recur)."""
    cutoff = now - EVENT_KEEP
    kept = {}
    for event, row in {**events, **new}.items():
        at = _mark(row if isinstance(row, dict) else {}, "at")
        if event.startswith("schedule:") and at is not None and at < cutoff:
            continue
        kept[event] = row
    return kept
