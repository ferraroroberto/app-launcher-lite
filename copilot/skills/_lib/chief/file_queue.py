"""`chief_ops.py queue` and `file-queue`: brief, queue and place issues in one command.

Lite: fleet-config's `chief/file_queue.py` with its seams changed. Issues are filed and read on
GitLab through `glab`, the model is a Copilot model id or `default`, a repo outside the launcher's
`gitlab_group` is refused, and there is no admission control, so a weight is stored only when given.

`queue <repo>#<N>...` handles the Board's "Queue from the Board (back|front)" message and re-queues an
issue already filed; `file-queue <repo>` creates the issue first. Each row gets the standard dispatch
brief (an existing one for that issue is kept), a model and `after no-lane:<repo>`.
`--where front` puts the refs at position 1 in the order given; `back` puts them before the first
queue row that is on the tail anchor (`plan tail`, machine-local beside the plan), else at the end.

A ref that is closed, unreadable, a record, outside the group or already on the plan prints
`QUEUE_REFUSED=` and is not queued; an unreadable tail anchor refuses everything before anything is
written or filed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import chief_plan
import gitlab_namespace
from active_issue import state_lock, write_rows
from fleet_core.hooks_state import atomic_write_text, state_dir

import runtime_files

from . import group_repos, journal, launcher, lite_file, plan_cli

BACK, FRONT, ONLY = "back", "front", "only"
BRIEF_DIRNAME = "chief-briefs"
TEMPLATE = Path(__file__).with_name("queue_brief.md")
TAIL_FILENAME = "chief-plan-tail.json"
DEFAULT_MODEL = "default"
TYPE_LABELS = ("bug", "enhancement", "documentation", "chore")
# Records kept open on purpose; no lane works one.
RECORD_LABELS = frozenset({"adr", "meta", "audit-meta"})


def _on_plan(doc: Dict[str, Any], ref: str) -> bool:
    return any(plan_cli.row_ref(row).lower() == ref.lower() for row in chief_plan.all_rows(doc))


# ---- the tail anchor -----------------------------------------------------------

def tail_path(plan_path: Path) -> Path:
    return plan_path.with_name(TAIL_FILENAME)


def read_tail(plan_path: Path) -> List[str]:
    """The anchor's refs; none set is empty. Raises ValueError for a file that cannot be read."""
    try:
        rows = json.loads(tail_path(plan_path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise ValueError(f"tail anchor unknown: {exc}") from exc
    refs = rows.get("refs", []) if isinstance(rows, dict) else None
    if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
        raise ValueError(f"tail anchor unknown: {TAIL_FILENAME} holds no list of refs")
    return refs


def write_tail(plan_path: Path, refs: List[str]) -> List[str]:
    """Replace the anchor (`[]` clears it); returns the refs as stored."""
    stored = ["".join(chief_plan.split_ref(ref)) for ref in refs]
    path = tail_path(plan_path)
    with state_lock(path):
        write_rows(path, {"refs": stored})
    return stored


def back_index(queue: List[Dict[str, Any]], tail: List[str]) -> int:
    """Where `back` inserts: before the first row on the anchor, else after the last row."""
    anchor = {ref.lower() for ref in tail}
    return next((i for i, row in enumerate(queue) if plan_cli.row_ref(row).lower() in anchor), len(queue))


# ---- the brief -----------------------------------------------------------------

def brief_path(repo: str, number: int) -> Path:
    return state_dir() / BRIEF_DIRNAME / f"{repo}-{number}.md"


def ensure_brief(repo: str, number: int, extra: str = "") -> Tuple[Path, str]:
    """`(path, source)`: the issue's brief, kept when it exists unless `extra` is given."""
    path = brief_path(repo, number)
    if path.is_file() and not extra:
        return path, "existing"
    text = TEMPLATE.read_text(encoding="utf-8")
    text = text.replace("__REF__", f"{repo}#{number}").replace("__EXTRA__", extra.strip())
    runtime_files.make_dirs(path.parent)
    atomic_write_text(path, text.rstrip() + "\n", newline="\n")
    return path, "new"


# ---- queueing ------------------------------------------------------------------

def _refusal(ref: str, doc: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """`(reason, title)`; reason None means the ref may be queued."""
    try:
        repo, local = chief_plan.split_ref(ref)
    except ValueError:
        return "not-a-ref", ""
    if _on_plan(doc, f"{repo}{local}"):
        return "already-on-plan", ""
    state = launcher.fetch_issue_state(repo, int(local[1:]))
    if state.get("error"):
        return f"issue-unread ({' '.join(str(state['error']).split())[:120]})", ""
    if str(state.get("state") or "").upper() != "OPEN":
        return "issue-closed", ""
    labels = {(label.get("name") or "").lower() for label in state.get("labels") or []}
    records = sorted(labels & RECORD_LABELS)
    if records:
        return f"record ({records[0]})", ""
    member, detail = group_repos.membership(repo)
    if member is False:
        return f"outside-group ({detail})", ""
    if member is None:
        print(f"GROUP=unknown repo={repo} reason={detail}")
    return None, chief_plan.short_text(str(state.get("title") or ref))


def queue_refs(plan_path: Path, refs: List[str], where: str, *, model: str, weight: Optional[str] = None,
               after: Optional[str] = None, extra: str = "") -> int:
    """Brief and queue each ref in one plan write; 0 only when every ref was queued."""
    tail = read_tail(plan_path)
    doc = chief_plan.load(plan_path)
    rows: List[Dict[str, Any]] = []
    refused = 0
    for ref in dict.fromkeys(ref.strip() for ref in refs):
        reason, title = _refusal(ref, doc)
        if reason is not None:
            print(f"QUEUE_REFUSED={ref} reason={reason}")
            refused += 1
            continue
        repo, local = chief_plan.split_ref(ref)
        path, source = ensure_brief(repo, int(local[1:]), extra)
        print(f"BRIEF={path} source={source}")
        conditions = f"no-lane:{repo}" + (f" {after}" if after else "")
        rows.append({"ref": f"{repo}{local}", "title": title, "brief": str(path),
                     "after": chief_plan.parse_after(conditions)})
    if not rows:
        return 1
    skipped: List[str] = []

    def mutate(plan: Dict[str, Any]) -> None:
        skipped.clear()
        at = 0 if where == FRONT else back_index(plan["queue"], tail)
        for row in rows:
            if _on_plan(plan, row["ref"]):
                skipped.append(row["ref"])
                continue
            chief_plan.add_item(plan, row["ref"], row["title"], at=at + 1, model=model, brief=row["brief"],
                                after=row["after"], weight=weight)
            at += 1

    try:
        written = chief_plan.update(plan_path, mutate)
    except TimeoutError as exc:  # a busy plan lock: `chief_ops.main` would read it as a launcher timeout
        raise ValueError(f"nothing queued: {exc}") from exc
    for row in rows:
        if row["ref"] in skipped:
            print(f"QUEUE_REFUSED={row['ref']} reason=already-on-plan")
            continue
        journal.log_transition(journal.journal_for_plan(plan_path), "filed", f"filed: {row['title']}", row["ref"])
        print(f"QUEUED={row['ref']} model={model} weight={weight or 'none'} "
              + plan_cli.position_line(written, row["ref"]))
    return 1 if refused or skipped else 0


# ---- filing --------------------------------------------------------------------

def _glab(args: List[str], host: str) -> subprocess.CompletedProcess:
    """One `glab` call; a glab that did not run or answer is a failed result with the reason."""
    try:
        return launcher.run_glab(args, host=host)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(args, -1, "", f"glab did not answer ({type(exc).__name__})")


def _my_username(host: str) -> str:
    res = _glab(["api", "user"], host)
    try:
        name = json.loads(res.stdout).get("username") if res.returncode == 0 else None
    except (ValueError, AttributeError):
        name = None
    if not name:
        raise ValueError(f"nothing filed: cannot read the signed-in GitLab user ({res.stderr.strip()})")
    return str(name)


def create_issue(repo: str, title: str, body_file: str, label: str) -> int:
    """The new issue's number; GitLab creates a label the project lacks. Raises ValueError when
    nothing was created; a create whose outcome cannot be read says so, and is never repeated blind."""
    owner, why = launcher.resolve_owner(repo)
    if owner is None:
        raise ValueError(f"nothing filed: {launcher.OWNER_UNKNOWN} ({why})")
    slug = f"{owner}/{repo}"
    host = gitlab_namespace.resolve_host(launcher.REPOS_ROOT / repo)
    body = Path(body_file).read_text(encoding="utf-8")
    res = _glab(["issue", "create", "--repo", slug, "--title", title, "--description", body,
                 "--label", label, "--assignee", _my_username(host), "--yes"], host)
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    url = next((line for line in reversed(lines) if lite_file.issue_number(line) is not None), "")
    if res.returncode != 0 or not url:
        raise ValueError(f"ISSUE=unknown: glab issue create did not confirm ({res.stderr.strip() or res.stdout.strip()}); "
                         "check the repo's issues before filing again")
    number = lite_file.issue_number(url)
    print(f"ISSUE={repo}#{number} url={url}")
    return number


# ---- the commands --------------------------------------------------------------

def _plan_path(args: argparse.Namespace) -> Path:
    return Path(args.plan_file) if args.plan_file else chief_plan.plan_file()


def cmd_queue(args: argparse.Namespace) -> int:
    return queue_refs(_plan_path(args), args.refs, args.where, model=args.model, weight=args.weight,
                      after=args.after)


def _check_before_filing(path: Path, args: argparse.Namespace) -> None:
    """Everything that can refuse a queued filing, read before the issue exists."""
    read_tail(path)
    chief_plan.load(path)
    if args.after:
        chief_plan.parse_after(args.after)
    if not chief_plan.is_model(args.model):
        raise ValueError(f"nothing filed: --model is not a model id or default: {args.model!r}")
    member, detail = group_repos.membership(args.repo)
    if member is False:
        raise ValueError(f"nothing filed: {args.repo} is not a project of the GitLab group {detail}, so it "
                         "cannot be queued (--where only files it)")


def cmd_file_queue(args: argparse.Namespace) -> int:
    path = _plan_path(args)
    extra = Path(args.brief_extra).read_text(encoding="utf-8") if args.brief_extra else ""
    if not Path(args.body_file).is_file():
        raise ValueError(f"nothing filed: no body file at {args.body_file}")
    if args.where != ONLY:
        _check_before_filing(path, args)
    number = create_issue(args.repo, args.title, args.body_file, args.label)
    if args.where == ONLY:
        print("PLAN=not-queued reason=where-only")
        return 0
    ref = f"{args.repo}#{number}"
    try:
        code = queue_refs(path, [ref], args.where, model=args.model, weight=args.weight, after=args.after,
                          extra=extra)
    except (OSError, ValueError) as exc:
        print(f"QUEUE_REFUSED={ref} reason={exc}")
        code = 1
    if code:
        print(f"TRY=chief_ops.py queue {ref} --where {args.where} (the issue is filed; never file it again)")
    return code


def _add_row_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--weight", default=None, choices=chief_plan.WEIGHTS,
                        help="stored on the row; Lite has no admission control that reads it")
    parser.add_argument("--after", default=None,
                        help="more conditions beside no-lane:<repo>: <repo>#<N> and/or no-lane:<repo>")
    parser.add_argument("--plan-file", default=None, help="override the plan path (tests)")


def add_parser(sub: argparse._SubParsersAction) -> None:
    q = sub.add_parser("queue", help="brief and queue filed issues (the Board's 'Queue from the Board' message)")
    q.add_argument("refs", nargs="+", help="<repo>#<number> ...")
    q.add_argument("--where", choices=(BACK, FRONT), default=BACK)
    q.add_argument("--model", default=DEFAULT_MODEL, help="a Copilot model id or default")
    _add_row_args(q)
    q.set_defaults(func=cmd_queue)

    f = sub.add_parser("file-queue", help="create an issue, then brief, queue and place it")
    f.add_argument("repo")
    f.add_argument("--title", required=True)
    f.add_argument("--body-file", required=True)
    f.add_argument("--label", required=True, choices=TYPE_LABELS)
    f.add_argument("--model", required=True, help="a Copilot model id or default")
    f.add_argument("--brief-extra", default=None, help="file whose text joins the brief's 'This run'")
    f.add_argument("--where", choices=(BACK, FRONT, ONLY), default=BACK,
                   help="only: file the issue without queueing it")
    _add_row_args(f)
    f.set_defaults(func=cmd_file_queue)
