"""`chief_ops.py drain`: queue unattended audit issues, then fill free worker slots.

Lite: fleet-config's `chief/drain.py` with four seams changed, everything else
as upstream. The open-issue scan reads the lite GitLab fleet through `glab`
(`fetch_open_issues`, rows in the shape `gh_issue_fetch` produced); the
audit-managed marker comes from `issue_host`; there is no machine-local
projects table, so no repo is switched off with `auto_ship = false`; dispatch
goes through the lite `chief/lite_lanes.py` with its rails. The generic brief is
the lite `drain_brief.md`. Owner-check labels are read through the GitLab owner
check (`owner_check/github.py`), so an opted-in scoped label still excludes an issue.

The chief runs this at the end of every turn, beside `wake`. It does the
mechanical half of "drain the backlog that can run unattended" and leaves the
judgment (verifying each merge, closing each lane) with the chief:

1. **Switch.** `auto_drain` from `/api/board/chief/settings`. Only a literal
   `true` is on. Off, missing or unreadable prints `DRAIN=off reason=...`
   and nothing else happens. A worker cap of 0 (ad-hoc mode) prints
   `DRAIN=cap-zero` and nothing else happens either: no intake, no dispatch.
2. **Intake.** An open issue joins the plan queue only when its body starts
   with an `<!-- audit-managed: kind=<kind> -->` marker (not
   `cleanup-deferred`), it has no owner or ledger label, it still lists an
   unchecked `- [ ]` finding, it is not already in
   the plan, drain never added it before, and its repo is not
   `auto_ship = false` in `hooks/projects.toml`.
   Then the queue triggers (`triggers.py`: a label, a red default-branch pipeline, a
   schedule), each behind its own switch. They only add rows, which carry `trigger`, and
   they record each event in the ledger's `events` mapping.
   Last, a row parked `blocked-by <ref>` whose blocker is merged in the plan or closed
   goes back to `queued` (`DRAIN_UNBLOCKED=`, one journal line); unreadable stays parked.
3. **Dispatch.** Queued rows are dispatched top-down through `cmd_dispatch`, with
   every one of its refusals, skipping a busy repo. A row that carries its own
   `brief` file is briefed with it, whoever queued the row; a row drain added
   with none gets the generic per-kind brief. Each dispatch prints
   `DRAIN_BRIEF=<path> source=row|generic`. A hand-queued row is dispatched
   only when it carries its own `brief` file, every `after` condition holds,
   its repo has no live session and its issue is open without an owner,
   validation or ledger label; each hand row left out prints why. A pass
   dispatches at most the free slots it measured at its start (a fresh spawn is
   not on the board for a while, so dispatch's own live count would read one
   lane too few). A repo another dispatch path is starting a lane in is skipped
   (`reason=repo-dispatch-in-flight`, `repo_hold.py`) and the rows behind it still
   dispatch; any other refusal or an unconfirmed dispatch ends the drain for
   this turn.

Drain's ledger (`chief-drain.json` in the hooks state dir) lists every ref it
ever queued. That is how it tells its own rows from hand-queued ones (which
only get the extra checks above), and how a row the chief removed stays
removed: the ref is in the ledger but no longer in the plan.

Every action prints one line (`DRAIN_ADDED=`, `DRAIN_OPENED=`, `DRAIN_DISPATCHED=`,
`DRAIN_BRIEF=`, `DRAIN_SKIPPED=<ref> reason=`, `DRAIN_STOPPED=<ref> reason=`), then the
summary `DRAIN=done added=N dispatched=M`. `--dry-run` prints `DRAIN_WOULD_*`
lines and writes nothing: no plan, no ledger, no brief, no dispatch.

**Idle slots.** When worker slots are still free after the last dispatch, the
summary is followed by `SLOTS_IDLE=<n> reason=<no-eligible-rows|all-after-unmet|
dispatch-stopped>` (plus `no_lane_blocked=<repos>` for rows only a live lane holds
back); an unreadable cap prints `SLOTS_IDLE=unknown`, and a full cap prints
nothing. A real run records the line, and `slots-idle` (the chief's Stop hook)
reads it back while it is under two minutes old, else counts the slots itself.
A session list the launcher could not read is `unknown`, never a count: drain starts
nothing and prints `DRAIN=unknown reason=sessions-unread` (a dry run:
`free_slots=unknown`), and `slots-idle` and `startable` print `unknown` with the reason.
At a worker cap of 0 no slot is ever idle: `slots-idle` says `SLOTS_IDLE=0`. Unless the settings carry a
literal `true` for `chief_ask_when_lane_free` ("Ask when a lane is free"), no idle slot is asked about
either: drain's idle line and `slots-idle` both read `SLOTS_IDLE=off reason=ask-off`.

**Startable rows** (Lite). `startable` is the launcher fallback wake's question before it rings
for free slots: can any queued row start? It runs drain's own row rule without the brief checks
(the chief writes a brief when it dispatches) and prints one line: `STARTABLE=yes ref=<repo>#<N>`,
`STARTABLE=no reason=slots-idle-asked|rows-held`, or `STARTABLE=unknown reason=...` when a read
the rule needs did not answer. It reads no `auto_drain` switch, dispatches and writes nothing.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import re
import time
import urllib.error
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

import chief_plan
import chief_plan_dismiss
import runtime_files
from active_issue import _iso_z, _now, state_lock, write_rows
from fleet_core.hooks_state import state_dir
from issue_host import _MARKER_RE
from owner_check import github as forge

from . import journal, launcher, lite_lanes, lite_rails, rails, repo_hold, triggers

logger = logging.getLogger(__name__)

LEDGER_FILENAME = "chief-drain.json"
# The last real drain's idle-slot line; the Stop hook reads it through `slots-idle` while it is this fresh.
LAST_FILENAME = "chief-drain-last.json"
LAST_FRESH_SECONDS = 120
# The `plan ask --id` that answers for idle slots when no agreed work is left to queue.
IDLE_ASK_ID = "slots-idle"
# The global chief setting "Ask when a lane is free"; off by default, so idle slots raise no question.
ASK_KEY = "chief_ask_when_lane_free"
ASK_OFF_LINE = "SLOTS_IDLE=off reason=ask-off"
BRIEF_DIRNAME = "chief-drain-briefs"
BRIEF_TEMPLATE = Path(__file__).with_name("drain_brief.md")
# Where the audit run section starts in the template; a trigger kind swaps everything after it.
RUN_MARKER = "## This run\n"
RUN_TEMPLATES = {
    triggers.CI_RUN_KIND: Path(__file__).with_name("drain_run_ci_run.md"),
    triggers.ISSUE_KIND: Path(__file__).with_name("drain_run_issue.md"),
}

# Lane tier per audit kind, by docs/model-tiers.md difficulty; unlisted kinds are easy.
# `chief_lane_models` maps a tier to one of the install's Copilot models.
KIND_TIERS = {"perf-review": "hard", "prompt-drift": "hard"}
DEFAULT_TIER = "easy"
# A plan row may carry fleet-config's Claude tier names; the dispatch route refuses them.
CLAUDE_TIER_NAMES = {"sonnet": "easy", "opus": "hard"}

# A deferral record, not a findings list: nothing in it is for a lane to fix.
EXCLUDED_KINDS = frozenset({"cleanup-deferred"})
# Owner-gated work, and the /codebase-audit ledger, which is not actionable.
EXCLUDED_LABELS = frozenset({"needs-owner", "needs-validation", "audit-meta"})

_DISPATCHED = re.compile(r"^DISPATCHED session=(\S+)", re.MULTILINE)
# An open finding is an unchecked task-list item. A standing ledger with none (a perf-review
# issue whose Fixes section reads "_Nothing over budget._") has no work for a lane.
_OPEN_FINDING = re.compile(r"^[ \t]*[-*][ \t]+\[ \][ \t]", re.MULTILINE)


# ---- pure decisions -----------------------------------------------------------

def drain_switch(reply: Any) -> Optional[str]:
    """None when `auto_drain` is on, else the `DRAIN=off` line. Unknown is never on."""
    return triggers.settings_switch(reply, "auto_drain", "DRAIN")


def cap_is_zero(reply: Any) -> bool:
    """True only when the settings say the worker cap is 0; a missing or unreadable cap is not 0."""
    settings = reply.get("settings") if isinstance(reply, dict) else None
    return isinstance(settings, dict) and settings.get("worker_cap") == 0


def ask_when_free(reply: Any) -> bool:
    """True only when the settings carry a literal `true`; off, missing, unreadable or not a boolean is off."""
    settings = reply.get("settings") if isinstance(reply, dict) else None
    return isinstance(settings, dict) and settings.get(ASK_KEY) is True


def lane_model(tier: str, settings: Dict[str, Any]) -> str:
    """The Copilot model the install maps `tier` to, else `default`: only a value dispatch accepts."""
    mapping = settings.get("lane_models")
    model = str(mapping.get(tier) or "").strip() if isinstance(mapping, dict) else ""
    if model == "default" or (model and model in (settings.get("copilot_models") or [])):
        return model
    found = f"names {model!r}, which is not an offered model," if model else "names no model"
    logger.info("ℹ️ chief drain: chief_lane_models %s for the %s tier; the lane runs with default", found, tier)
    return "default"


def no_ship_repos(tables: Dict[str, dict]) -> Set[str]:
    """Repos whose merge publishes (`auto_ship = false`), lowercased."""
    return {name.lower() for name, table in tables.items() if table.get("auto_ship") is False}


def plan_refs(doc: Dict[str, Any]) -> Set[str]:
    """Every `<repo>#<N>` the plan names, in its queue, its history or as a lane's item."""
    refs = {f"{row['repo']}{row['ref']}" for row in chief_plan.all_rows(doc)}
    refs.update(f"{lane['repo']}{lane['item']}" for lane in doc["lanes"] if lane.get("item"))
    return {ref.lower() for ref in refs}


def marker_kind(body: str) -> Optional[str]:
    """The kind named by a body's top-line audit-managed marker, or None."""
    m = _MARKER_RE.match((body or "").lstrip())
    return m.group(1) if m else None


def select_intake(
    issues: List[Dict[str, Any]],
    doc: Dict[str, Any],
    ledger_refs: Set[str],
    no_ship: Set[str],
    settings: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, str]], List[Tuple[str, str]]]:
    """`(adds, skips)`: the audit issues to queue, and each audit issue left out with why.

    An issue with no audit marker is not drain's business and is never reported.
    """
    in_plan = plan_refs(doc)
    known = {ref.lower() for ref in ledger_refs}
    adds: List[Dict[str, str]] = []
    skips: List[Tuple[str, str]] = []
    for issue in issues:
        kind = marker_kind(issue.get("body") or "")
        if kind is None:
            continue
        repo = (issue.get("repository") or {}).get("name") or ""
        ref = f"{repo}#{issue.get('number')}"
        labels = {(label.get("name") or "").lower() for label in issue.get("labels") or []}
        if kind in EXCLUDED_KINDS:
            reason = f"kind-{kind}"
        elif labels & EXCLUDED_LABELS:
            reason = "label-" + sorted(labels & EXCLUDED_LABELS)[0]
        elif not _OPEN_FINDING.search(issue.get("body") or ""):
            reason = "no-open-findings"
        elif ref.lower() in in_plan:
            reason = "in-plan"
        elif ref.lower() in known:
            reason = "removed-from-plan"
        elif repo.lower() in no_ship:
            reason = "auto-ship-off"
        else:
            model = lane_model(KIND_TIERS.get(kind, DEFAULT_TIER), settings or {})
            adds.append({"ref": ref, "kind": kind, "model": model,
                         "title": triggers.clean_title(issue.get("title") or "", kind)})
            continue
        skips.append((ref, reason))
    return adds, skips


def apply_adds(doc: Dict[str, Any], adds: List[Dict[str, Any]]) -> None:
    """Queue each add. A ref already in the plan is skipped: the plan may have changed since intake read it."""
    for add in adds:
        if add["ref"].lower() in plan_refs(doc):
            continue
        chief_plan.add_item(doc, add["ref"], add["title"], model=add["model"], note=f"auto-drain {add['kind']}",
                            brief=add.get("brief"), trigger=add.get("trigger"))


def queued_rows(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every `queued` row in plan order; parked, merged, waiting and in-flight rows are never drain's."""
    return [row for row in doc["queue"] if row["status"] == chief_plan.QueueStatus.QUEUED]


def _issue_closed(doc: Dict[str, Any], repo: str, local: str) -> Tuple[bool, str]:
    """`(closed, detail)`: the plan says merged or closed, else GitHub says closed; unreadable is not closed."""
    for row in chief_plan.all_rows(doc):
        if (row["repo"].lower() == repo.lower() and row["ref"] == local
                and row["status"] in chief_plan.FINAL):
            return True, ""
    state = launcher.fetch_issue_state(repo, int(local[1:]))
    if state.get("error"):
        return False, "unreadable"
    return str(state.get("state") or "").upper() == "CLOSED", ""


def unblocked_rows(doc: Dict[str, Any]) -> List[Tuple[str, str]]:
    """`(ref, blocker)` for each parked `blocked-by` row whose blocker is merged or closed; an unreadable
    blocker is not closed. One forge read per row, so callers run it before taking the plan lock."""
    return [pair for pair in chief_plan.blocked_rows(doc)
            if _issue_closed(doc, *chief_plan.split_ref(pair[1]))[0]]


def _unblock(args: argparse.Namespace, plan_path: Path, doc: Dict[str, Any]) -> Dict[str, Any]:
    """Re-queue each row `unblocked_rows` names, journalling each one; the plan as it now stands."""
    ready = unblocked_rows(doc)
    if args.dry_run or not ready:
        for ref, blocker in chief_plan.requeue_unblocked(doc, ready):  # in memory: the preview sees them
            print(f"DRAIN_WOULD_UNBLOCK={ref} blocker={blocker}")
        return doc
    done: List[Tuple[str, str]] = []
    doc = chief_plan.update(plan_path, lambda d: done.extend(chief_plan.requeue_unblocked(d, ready)))
    for ref, blocker in done:
        print(f"DRAIN_UNBLOCKED={ref} blocker={blocker}")
        journal.log_transition(journal.journal_for_plan(plan_path), "note",
                               f"unblocked: {ref} (blocker {blocker} closed)", ref, actor=getattr(args, "actor", None))
    return doc


def _unmet_iter(after: str, doc: Dict[str, Any], busy: Set[str]) -> Iterator[str]:
    """Each `after` condition that does not hold, as `<token> (<why>)`, in order and lazily."""
    for token in after.split():
        if token.startswith("no-lane:"):
            if token[len("no-lane:"):].lower() in busy:
                yield f"{token} (lane live)"
            continue
        repo, local = chief_plan.split_ref(token)
        closed, detail = _issue_closed(doc, repo, local)
        if not closed:
            yield f"{token} ({detail or 'not merged'})"


def unmet_after(after: str, doc: Dict[str, Any], busy: Set[str]) -> Optional[str]:
    """The first `after` condition that does not hold, as `<token> (<why>)`; None when all do."""
    return next(_unmet_iter(after, doc, busy), None)


def no_lane_blockers(after: str, doc: Dict[str, Any], busy: Set[str]) -> Set[str]:
    """The repos whose live lane holds a row back, when that is all holding it back; else empty."""
    unmet = list(_unmet_iter(after, doc, busy))
    if not unmet or not all(item.startswith("no-lane:") for item in unmet):
        return set()
    return {item.split(" ", 1)[0][len("no-lane:"):].lower() for item in unmet}


def _brief_unreadable(path: str) -> Optional[str]:
    """The `reason=` text when the brief file cannot be loaded for dispatch; None when it can."""
    try:
        lite_lanes.load_dispatch_brief(path)
    except ValueError as exc:
        return f"brief-unreadable ({exc})"
    return None


def hand_row_skip(row: Dict[str, Any], doc: Dict[str, Any], busy: Set[str],
                  need_brief: bool = True) -> Optional[str]:
    """Why a hand-queued row is not dispatched this turn (the `reason=` text); None means eligible.

    Cheapest checks first: a row with no brief never costs a `gh` read. A read that
    cannot say is its own reason, never a pass. `need_brief` False leaves the brief out and
    asks only whether the row can start at all.
    """
    if need_brief:
        if not row.get("brief"):
            return "no-brief"
        unreadable = _brief_unreadable(row["brief"])
        if unreadable:
            return unreadable
    unmet = unmet_after(row["after"], doc, busy) if row.get("after") else None
    if unmet is not None:
        return f"after-unmet ({unmet})"
    if row["repo"].lower() in busy:
        return "repo-busy"
    state = launcher.fetch_issue_state(row["repo"], int(row["ref"][1:]))
    if state.get("error"):
        return "state-unknown"
    if str(state.get("state") or "").upper() == "CLOSED":
        return "issue-closed"
    labels = {(label.get("name") or "").lower() for label in state.get("labels") or []}
    if labels & EXCLUDED_LABELS:
        return "label-" + sorted(labels & EXCLUDED_LABELS)[0]
    return None


def row_skip(row: Dict[str, Any], doc: Dict[str, Any], known: Set[str], busy: Set[str],
             need_brief: bool = True) -> Optional[str]:
    """Why a queued row is not dispatched this turn; None means eligible.

    `known` is drain's own refs (lowercased): those only need a free repo, hand rows all of `hand_row_skip`.
    A brief the chief set on a drain-owned row must be readable too: dispatch uses it in place of the
    generic one, and falling back to the generic brief would reverse the chief's scope.
    """
    if f"{row['repo']}{row['ref']}".lower() in known:
        if row["repo"].lower() in busy:
            return "repo-busy"
        return _brief_unreadable(row["brief"]) if need_brief and row.get("brief") else None
    return hand_row_skip(row, doc, busy, need_brief)


def note_skip(reason: str, row: Dict[str, Any], doc: Dict[str, Any], busy: Set[str],
              reasons: List[str], blockers: Set[str]) -> None:
    """Collect a skipped row's reason, and the repos whose live lane alone holds it back."""
    reasons.append(reason)
    if reason.startswith("after-unmet (no-lane:"):
        blockers.update(no_lane_blockers(row["after"], doc, busy))


def idle_line(free: Optional[int], reasons: List[str], blockers: Set[str],
              stopped: bool = False, dispatchable: bool = False) -> Optional[str]:
    """The `SLOTS_IDLE=` line for `free` slots nothing filled; None when no slot is idle.

    `free` None is an unreadable cap or occupancy: its own state, never silence. `reasons` holds
    every skipped row's `reason=` text.
    """
    if free is None:
        return "SLOTS_IDLE=unknown reason=cap-unreadable"
    if free <= 0:
        return None
    if stopped:
        reason = "dispatch-stopped"
    elif dispatchable:
        reason = "dispatchable-rows"
    elif reasons and all(item.startswith("after-unmet") for item in reasons):
        reason = "all-after-unmet"
    else:
        reason = "no-eligible-rows"
    suffix = f" no_lane_blocked={','.join(sorted(blockers))}" if blockers else ""
    return f"SLOTS_IDLE={free} reason={reason}{suffix}"


def record_lane(doc: Dict[str, Any], repo: str, local_ref: str, sid: str, model: Optional[str]) -> None:
    """The lane exactly as `plan lane <repo> building --item #N --session <sid>` writes it."""
    chief_plan.set_lane(doc, repo, "building", item=local_ref, session=sid, model=model)
    chief_plan.set_item(doc, f"{repo}{local_ref}", status=chief_plan.QueueStatus.BUILDING)


# ---- state ----------------------------------------------------------------------

def ledger_file() -> Path:
    return state_dir() / LEDGER_FILENAME


def load_ledger_doc(path: Path) -> Dict[str, Any]:
    """The whole ledger: `refs` (`{ref: {kind, added_at}}`), plus the triggers' `events`
    (`{event id: {ref, at}}`) and `marks` (`{name: iso time}`). A missing file is empty; an
    unparseable one, or one whose mappings are not mappings, raises ValueError."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "refs": {}, "events": {}, "marks": {}}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path.name} unreadable: {exc}") from exc
    refs = doc.get("refs") if isinstance(doc, dict) else None
    if not isinstance(refs, dict):
        raise ValueError(f"{path.name} has no refs mapping")
    for key in ("events", "marks"):
        if not isinstance(doc.setdefault(key, {}), dict):
            raise ValueError(f"{path.name} has a {key} entry that is not a mapping")
    return doc


def load_ledger(path: Path) -> Dict[str, Any]:
    """`{ref: {kind, added_at}}`; a missing file is empty, an unparseable one raises ValueError."""
    return load_ledger_doc(path)["refs"]


def last_file() -> Path:
    return state_dir() / LAST_FILENAME


def record_last(line: str) -> None:
    """Keep the last real drain's idle-slot line for the Stop hook; a failed write only costs a re-check."""
    path = last_file()
    try:
        with state_lock(path):
            write_rows(path, {"at": time.time(), "line": line})
    except OSError as exc:
        logger.warning("⚠️ chief drain: could not record %s (%s); the Stop hook re-checks live", LAST_FILENAME, exc)


def read_last(now: float) -> Optional[str]:
    """The recorded idle-slot line when it is under `LAST_FRESH_SECONDS` old; else None."""
    try:
        doc = json.loads(last_file().read_text(encoding="utf-8"))
        age = now - float(doc["at"])
        line = doc["line"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return line if isinstance(line, str) and line.startswith("SLOTS_IDLE=") and 0 <= age < LAST_FRESH_SECONDS else None


def remember(path: Path, adds: List[Dict[str, Any]], events: Optional[Dict[str, Dict[str, str]]] = None,
             marks: Optional[Dict[str, str]] = None) -> None:
    """Record the refs drain queued, the trigger events it consumed and the triggers' pass times."""
    now = _now()
    with state_lock(path):
        doc = load_ledger_doc(path)
        stamp = _iso_z(now)
        for add in adds:
            doc["refs"][add["ref"]] = {"kind": add["kind"], "added_at": stamp}
        write_rows(path, {"version": 1, "refs": doc["refs"],
                          "events": triggers.merge_events(doc["events"], events or {}, now),
                          "marks": {**doc["marks"], **(marks or {})}})


def write_brief(ref: str, kind: str) -> Path:
    """The generic lane brief: the shared preamble, then what this kind of row asks of the lane."""
    text = BRIEF_TEMPLATE.read_text(encoding="utf-8")
    run_file = RUN_TEMPLATES.get(kind)
    if run_file is not None:
        preamble, marker, _audit_run = text.partition(RUN_MARKER)
        text = preamble + marker + "\n" + run_file.read_text(encoding="utf-8")
    text = text.replace("__REF__", ref).replace("__KIND__", kind)
    path = state_dir() / BRIEF_DIRNAME / (ref.replace("#", "-") + ".md")
    runtime_files.make_dirs(path.parent)
    runtime_files.save_text(path, text)
    return path


def _repo_issues(repo: str) -> List[Dict[str, Any]]:
    rows = forge._json(["issue", "list", "--repo", forge._slug(repo), "--per-page", "100", "--output", "json"])
    return [{"number": r.get("iid"), "title": r.get("title") or "", "body": r.get("description") or "",
             "labels": [{"name": forge.plain_label(str(name))} for name in r.get("labels") or []],
             "author": {"login": (r.get("author") or {}).get("username") or ""},
             "repository": {"name": repo}}
            for r in rows or [] if isinstance(r, dict)]


def fetch_open_issues() -> Tuple[List[Dict[str, Any]], List[Tuple[str, str]]]:
    """Open issues across the lite GitLab fleet; a repo glab cannot read is an error row. Tests replace it."""
    issues: List[Dict[str, Any]] = []
    errors: List[Tuple[str, str]] = []
    for repo in forge.fleet_repo_names():
        try:
            issues.extend(_repo_issues(repo))
        except forge.GhError as exc:
            errors.append((repo, str(exc)))
    return issues, errors


# ---- the command -------------------------------------------------------------

def _dispatch_one(args: argparse.Namespace, row: Dict[str, Any], brief_file: str) -> Tuple[Optional[str], str]:
    """`(sid, output)` from one guard-railed `cmd_dispatch`; `sid` None means it did not dispatch."""
    ns = argparse.Namespace(
        repo=row["repo"], number=int(row["ref"][1:]), mode="start", model=row.get("model"),
        effort=None, brief_file=brief_file, plan_gate=False, yolo_confirmed=False, owner_asked=False,
        allow_during_fleet_job=False, base_url=args.base_url,
    )
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = lite_lanes.cmd_dispatch(ns)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return None, buf.getvalue() + f"DISPATCH=failed reason={exc}\n"
    match = _DISPATCHED.search(buf.getvalue())
    # rc 0 with no session id means the launcher spawned something this call cannot name.
    sid = match.group(1) if rc == 0 and match and match.group(1) != "None" else None
    if rc == 0 and sid is None:
        return None, buf.getvalue() + "DISPATCH=unconfirmed reason=no-session-id\n"
    return sid, buf.getvalue()


def _start_lane(args: argparse.Namespace, plan_path: Path, row: Dict[str, Any], sid: str) -> Dict[str, Any]:
    """Record a dispatched lane in the plan and journal it; the updated plan. The Board's journal
    is where a lane that started without the owner shows; `args.actor` names who drained."""
    doc = chief_plan.update(
        plan_path, lambda d: record_lane(d, row["repo"], row["ref"], sid, row.get("model")))
    ref = f"{row['repo']}{row['ref']}"
    journal.log_transition(journal.journal_for_plan(plan_path), "dispatched", f"lane started on {ref}",
                           ref, actor=getattr(args, "actor", None))
    return doc


def _skipped_held(ref: str, output: str, row: Dict[str, Any], doc: Dict[str, Any], busy: Set[str],
                  reasons: List[str], blockers: Set[str]) -> bool:
    """Whether a dispatch did not start because another path is starting a lane in the repo: that
    row is skipped and the other repos still fill."""
    if repo_hold.SKIP_LINE not in output:
        return False
    print(f"DRAIN_SKIPPED={ref} reason=repo-dispatch-in-flight")
    note_skip("repo-dispatch-in-flight", row, doc, busy, reasons, blockers)
    busy.add(row["repo"].lower())
    return True


def _free_slots(args: argparse.Namespace, columns: Dict[str, Any], reply: Dict[str, Any]) -> Optional[int]:
    cap, managed, scope_error = lite_rails.worker_cap_inputs(reply.get("settings") or {})
    if scope_error:
        return None
    alive = rails.alive_worker_count(columns, exclude_sid=rails.caller_session_id(), managed_sids=managed)
    return max(cap - alive, 0)


def _taken_kinds(doc: Dict[str, Any], ledger: Dict[str, Any], adds: List[Dict[str, Any]]) -> Dict[str, str]:
    """Each lowercased ref in the plan or added this pass, mapped to the kind drain queued it as ('' if hand-queued)."""
    kinds = {ref.lower(): str(row.get("kind") or "") for ref, row in ledger.items() if isinstance(row, dict)}
    taken = {ref: kinds.get(ref, "") for ref in plan_refs(doc)}
    taken.update({add["ref"].lower(): add["kind"] for add in adds})
    return taken


def _intake(args: argparse.Namespace, plan_path: Path, ledger_path: Path,
            fetch: Callable[[], Tuple[List[Dict[str, Any]], List[Tuple[str, str]]]],
            settings: Dict[str, Any],
            ) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, str]]]:
    """Queue the eligible audit issues, then whatever the switched-on triggers pick, then re-queue the
    parked rows whose blocker closed; returns `(plan, ledger, adds)` as they now stand."""
    no_ship = no_ship_repos({})
    issues, errors = fetch()
    for repo, reason in errors:
        print(f"DRAIN_SKIPPED={repo} reason=fetch-error ({reason.splitlines()[0] if reason else '?'})")
    doc = chief_plan.load(plan_path)
    ledger_doc = load_ledger_doc(ledger_path)
    ledger = ledger_doc["refs"]
    adds, skips = select_intake(issues, doc, set(ledger), no_ship, settings)
    # Slow work (the CI read, opening a red-CI issue) runs here, before any lock is taken.
    picked = triggers.collect(settings, issues, {repo.lower() for repo, _ in errors},
                              _taken_kinds(doc, ledger, adds), ledger_doc, _now(), args.dry_run)
    adds += picked.adds
    for line in picked.lines:
        print(line)
    for ref, reason in skips + picked.skips:
        print(f"DRAIN_SKIPPED={ref} reason={reason}")
    verb = "DRAIN_WOULD_ADD" if args.dry_run else "DRAIN_ADDED"
    for add in adds:
        trigger = f" trigger={add['trigger']}" if add.get("trigger") else ""
        print(f"{verb}={add['ref']} kind={add['kind']} model={add['model'] or 'default'}{trigger}")
    if args.dry_run:
        apply_adds(doc, adds)  # in memory only, so the dispatch preview sees the new rows
    elif adds or picked.events or picked.marks:
        # Plan first: a ledger entry without its plan row would read as "removed" forever.
        if adds:
            doc = chief_plan.update(plan_path, lambda d: apply_adds(d, adds))
        remember(ledger_path, adds, picked.events, picked.marks)
    doc = _unblock(args, plan_path, doc)
    ledger = {**ledger, **{add["ref"]: {"kind": add["kind"]} for add in adds}}
    return doc, ledger, adds


def _board_unusable(board: Dict[str, Any]) -> Optional[str]:
    """The `reason=` for a board whose session list was not read, or is a stale copy, else None.
    A stale copy can miss a lane just started, so it never says a row is dispatchable."""
    unread = lite_rails.sessions_unread_refusal(board)
    if unread:
        return unread
    return lite_rails.SESSIONS_STALE if lite_rails.stale_board_refusal(board) else None


def _drain_unread(args: argparse.Namespace, added: int, unread: str) -> int:
    """No row is previewed or started and no slot counted on a session list not read, or stale."""
    line = f"SLOTS_IDLE=unknown reason={unread}"
    if args.dry_run:
        print(f"DRAIN=dry-run added={added} dispatched=unknown free_slots=unknown")
    else:
        token = lite_rails.SESSIONS_STALE if unread == lite_rails.SESSIONS_STALE else "sessions-unread"
        print(f"DRAIN=unknown reason={token} added={added}")
        record_last(line)
    print(line)
    return 1


def cmd_drain(args: argparse.Namespace, fetch: Optional[Callable] = None) -> int:
    try:
        reply = launcher._request(args.base_url, "/api/board/chief/settings")
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print(f"DRAIN=off reason=settings-unreadable ({exc})")
        return 0
    off = drain_switch(reply)
    if off is not None:
        print(off)
        return 0
    if cap_is_zero(reply):
        print("DRAIN=cap-zero")
        return 0

    settings = reply["settings"]
    plan_path = Path(args.plan_file) if args.plan_file else chief_plan.plan_file()
    ledger_path = ledger_file()
    try:
        doc, ledger, adds = _intake(args, plan_path, ledger_path, fetch or fetch_open_issues, settings)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"DRAIN=unknown reason=intake-failed ({exc})")
        return 1

    board = lite_rails.read_board(args.base_url)
    unread = _board_unusable(board)
    if unread:
        return _drain_unread(args, len(adds), unread)
    columns = board.get("columns") or {}
    busy = set(rails.repo_occupancy(columns, exclude_sid=rails.caller_session_id()))
    known = {ref.lower() for ref in ledger}
    free = _free_slots(args, columns, reply)
    dispatched = 0
    reasons: List[str] = []
    blockers: Set[str] = set()
    stopped = False
    for row in queued_rows(doc):
        ref = f"{row['repo']}{row['ref']}"
        if free is not None and dispatched >= free:
            # A fresh spawn is not on the board for a while, so dispatch's own live count would
            # read one lane too few; the slots measured at the start are all this pass may fill.
            break
        reason = row_skip(row, doc, known, busy)
        if reason is not None:
            print(f"DRAIN_SKIPPED={ref} reason={reason}")
            note_skip(reason, row, doc, busy, reasons, blockers)
            continue
        tier = CLAUDE_TIER_NAMES.get(row.get("model") or "")
        if tier and row["model"] not in (settings.get("copilot_models") or []):
            row = {**row, "model": lane_model(tier, settings)}
            if not args.dry_run:
                # The plan first, so the row and the dispatch name the same model.
                doc = chief_plan.update(
                    plan_path, lambda d, ref=ref, m=row["model"]: chief_plan.set_item(d, ref, model=m))
        model = row.get("model") or "default"
        if args.dry_run:
            busy.add(row["repo"].lower())
            dispatched += 1
            print(f"DRAIN_WOULD_DISPATCH={ref} model={model}")
            continue
        if row.get("brief"):
            brief_file, source = row["brief"], "row"
        else:
            brief_file, source = str(write_brief(ref, (ledger.get(ref) or {}).get("kind") or "audit")), "generic"
        print(f"DRAIN_BRIEF={brief_file} source={source}")
        sid, output = _dispatch_one(args, row, brief_file)
        print(output, end="" if output.endswith("\n") or not output else "\n")
        if sid is None and _skipped_held(ref, output, row, doc, busy, reasons, blockers):
            continue
        if sid is None:
            reason = "unconfirmed" if "DISPATCH=unconfirmed" in output else "refused"
            print(f"DRAIN_STOPPED={ref} reason={reason}")
            stopped = True
            break
        doc = _start_lane(args, plan_path, row, sid)
        busy.add(row["repo"].lower())
        dispatched += 1
        print(f"DRAIN_DISPATCHED={ref} session={sid} model={model}")
    if args.dry_run:
        print(f"DRAIN=dry-run added={len(adds)} dispatched={dispatched} "
              f"free_slots={'unknown' if free is None else free}")
    else:
        print(f"DRAIN=done added={len(adds)} dispatched={dispatched}")
    line = idle_line(None if free is None else free - dispatched, reasons, blockers, stopped=stopped)
    line = line and (line if ask_when_free(reply) else ASK_OFF_LINE)
    if line:
        print(line)
    if not args.dry_run:
        record_last(line or "SLOTS_IDLE=0")
    return 0


# ---- the Stop hook's read -----------------------------------------------------------

def covering_ask(doc: Dict[str, Any]) -> Optional[str]:
    """The id of the open `plan ask` that answers for idle slots (`--id slots-idle`), else None."""
    for row in doc["waiting_on_owner"]:
        if row.get("question") and row.get("id") == IDLE_ASK_ID:
            return IDLE_ASK_ID
    return None


def _switch_off_line(off: str) -> str:
    """`DRAIN=off reason=..` as the idle-slot line: an unreadable switch is unknown, a set one is off."""
    reason = off.partition("reason=")[2].split()[0]
    if reason == "settings-unreadable":
        return "SLOTS_IDLE=unknown reason=settings-unreadable"
    return f"SLOTS_IDLE=off reason={reason}"


def live_idle_line(args: argparse.Namespace, plan_path: Path) -> str:
    """Count the idle slots now, dispatching and writing nothing. A row drain has not started yet
    counts as idle (`dispatchable-rows`): the chief ended its turn without draining."""
    try:
        reply = launcher._request(args.base_url, "/api/board/chief/settings")
    except (urllib.error.URLError, TimeoutError, ValueError):
        return "SLOTS_IDLE=unknown reason=settings-unreadable"
    off = drain_switch(reply)
    if off is not None:
        return _switch_off_line(off)
    try:
        # One plain read: the Stop hook allows this check seconds, not a fresh build's wait.
        board = launcher._request(args.base_url, "/api/board")
        doc = chief_plan.load(plan_path)
        known = {ref.lower() for ref in load_ledger(ledger_file())}
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return "SLOTS_IDLE=unknown reason=state-unreadable"
    unread = _board_unusable(board)
    if unread:
        return f"SLOTS_IDLE=unknown reason={unread}"
    columns = board.get("columns") or {}
    free = _free_slots(args, columns, reply)
    if free is None or free <= 0:
        return idle_line(free, [], set()) or "SLOTS_IDLE=0"
    chief_plan.requeue_unblocked(doc, unblocked_rows(doc))  # in memory, as the next drain would
    busy = set(rails.repo_occupancy(columns, exclude_sid=rails.caller_session_id()))
    reasons: List[str] = []
    blockers: Set[str] = set()
    dispatchable = False
    for row in queued_rows(doc):
        reason = row_skip(row, doc, known, busy)
        if reason is None:
            dispatchable = True
            busy.add(row["repo"].lower())
        else:
            note_skip(reason, row, doc, busy, reasons, blockers)
    return idle_line(free, reasons, blockers, dispatchable=dispatchable) or "SLOTS_IDLE=0"


def _fixed_idle_line(base_url: str) -> Optional[str]:
    """The idle-slot line settings alone decide, else None: a cap of 0 is `SLOTS_IDLE=0`, and "Ask when
    a lane is free" off (or unreadable) is `off reason=ask-off`. Read before any recorded line, so a
    line kept before the owner saved either setting never holds a turn."""
    try:
        reply = launcher._request(base_url, "/api/board/chief/settings")
    except (urllib.error.URLError, TimeoutError, ValueError):
        return ASK_OFF_LINE
    if cap_is_zero(reply):
        return "SLOTS_IDLE=0"
    return None if ask_when_free(reply) else ASK_OFF_LINE


def _idle_dismissed(plan_path: Path, value: str) -> bool:
    try:
        return chief_plan_dismiss.idle_covered(plan_path, IDLE_ASK_ID, value)
    except OSError as exc:
        logger.warning("⚠️ chief slots-idle: dismissal record unreadable (%s); treating the slots as uncovered", exc)
        return False


def cmd_slots_idle(args: argparse.Namespace) -> int:
    """`chief_ops.py slots-idle`: the idle-slot line, from the last drain when it is under two
    minutes old, else counted now; plus `SLOTS_COVERED=<id>` when an open ask answers for it.
    The chief's Stop hook holds the turn end on it."""
    plan_path = Path(args.plan_file) if args.plan_file else chief_plan.plan_file()
    line = _fixed_idle_line(args.base_url) or read_last(time.time()) or live_idle_line(args, plan_path)
    print(line)
    value = line[len("SLOTS_IDLE="):].split()[0]
    if value not in ("0", "off"):
        try:
            covered = covering_ask(chief_plan.load(plan_path))
        except ValueError as exc:
            logger.warning("⚠️ chief slots-idle: plan unreadable (%s); treating the slots as uncovered", exc)
            covered = None
        # The owner removed the idle-slots question on the Board: that covers this count of idle slots.
        if not covered and _idle_dismissed(plan_path, value):
            covered = IDLE_ASK_ID
        if covered:
            print(f"SLOTS_COVERED={covered}")
    return 0


# ---- the launcher fallback wake's read ----------------------------------------------

def _unevaluated(reason: str) -> bool:
    """A `row_skip` reason that says the rule could not be read, not that the row is held."""
    return reason == "state-unknown" or reason.endswith("(unreadable))")


def startable_line(args: argparse.Namespace, plan_path: Path) -> str:
    """The `STARTABLE=` line: whether any queued row could start now. A row found startable
    wins; otherwise one unevaluated row makes the whole answer unknown, never `no`."""
    try:
        doc = chief_plan.load(plan_path)
        if covering_ask(doc):
            return "STARTABLE=no reason=slots-idle-asked"
        known = {ref.lower() for ref in load_ledger(ledger_file())}
        board = launcher._request(args.base_url, "/api/board")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return f"STARTABLE=unknown reason=state-unreadable ({exc})"
    unread = _board_unusable(board)
    if unread:
        return f"STARTABLE=unknown reason={unread}"
    columns = board.get("columns") or {}
    busy = set(rails.repo_occupancy(columns, exclude_sid=rails.caller_session_id()))
    chief_plan.requeue_unblocked(doc, unblocked_rows(doc))  # in memory, as the next drain would
    rows = queued_rows(doc)
    unknown = None
    for row in rows:
        ref = f"{row['repo']}{row['ref']}"
        reason = row_skip(row, doc, known, busy, need_brief=False)
        if reason is None:
            return f"STARTABLE=yes ref={ref}"
        if unknown is None and _unevaluated(reason):
            unknown = f"{ref} {reason}"
    if unknown:
        return f"STARTABLE=unknown reason={unknown}"
    return f"STARTABLE=no reason=rows-held queued={len(rows)}"


def cmd_startable(args: argparse.Namespace) -> int:
    print(startable_line(args, Path(args.plan_file) if args.plan_file else chief_plan.plan_file()))
    return 0


def add_parsers(sub: argparse._SubParsersAction) -> None:
    """Mount `drain` and `slots-idle` with fleet-config's argv, and Lite's `startable`."""
    dr = sub.add_parser("drain", help="queue unattended audit issues and fill free worker slots")
    dr.add_argument("--dry-run", action="store_true", help="print what it would add and dispatch; write nothing")
    dr.add_argument("--plan-file", default=None, help="plan to read and write (default: the live chief plan)")
    dr.add_argument("--base-url", default=launcher.DEFAULT_BASE_URL)
    dr.set_defaults(func=cmd_drain)

    si = sub.add_parser("slots-idle", help="idle worker slots: the last drain's line, else counted now")
    si.add_argument("--plan-file", default=None)
    si.add_argument("--base-url", default=launcher.DEFAULT_BASE_URL)
    si.set_defaults(func=cmd_slots_idle)

    st = sub.add_parser("startable", help="whether any queued row could start now; writes nothing")
    st.add_argument("--plan-file", default=None)
    st.add_argument("--base-url", default=launcher.DEFAULT_BASE_URL)
    st.set_defaults(func=cmd_startable)
