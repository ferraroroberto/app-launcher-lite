"""`chief_ops.py crosscheck <repo>#<N>`: advance a merged lane when `verify` could not say.

`verify --expect merged` is `STATUS=UNKNOWN` when git or glab cannot be read, which is not a
pass. It must not hold the queue either, so the chief cross-checks the two other GitLab reads the
autopilot judges on, the issue and the merge request that closes it:

  CROSSCHECK=merged       the issue is closed and a closing merge request is merged. The lane is
                          stopped first (when `--sid` names it and it is live), then the plan row
                          is marked merged with a note that records the verifier gap. The chief
                          dispatches the next queued row afterwards.
  CROSSCHECK=asked        the sources disagree or one could not be read. A Board question
                          `crosscheck-<repo>-<N>` is filed once, and nothing else changes.
  CROSSCHECK=not-merged   the issue is open and no merge request is merged: the lane is not done.

Exit 0 only on `merged`. A failed stop leaves the plan untouched (`STOP=unconfirmed`, exit 1),
so a finished session never sits in the repo the next dispatch needs.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import chief_plan

from . import autopilot, journal

ACTOR = "chief"
MERGED, DISAGREE, UNKNOWN, NOT_MERGED = "merged", "disagree", "unknown", "not-merged"


def agreement(issue: Dict[str, Any], merged: List[Optional[bool]]) -> Tuple[str, str]:
    """`(verdict, reason)` from the issue read and the closing merge requests' merged flags; pure."""
    if issue.get("error"):
        return UNKNOWN, f"issue unread: {issue['error']}"
    state = issue.get("state")
    if state != "CLOSED":
        if True in merged:
            return DISAGREE, "a merge request is merged but the issue is still open"
        return NOT_MERGED, "the issue is open and no merge request is merged"
    if not issue.get("mrs"):
        return DISAGREE, "the issue is closed but no merge request closed it"
    if True in merged:
        return MERGED, "issue closed, merge request merged"
    if None in merged:
        return UNKNOWN, "the closing merge request could not be read"
    return DISAGREE, "the issue is closed but its closing merge request is not merged"


def read_agreement(repo: str, number: int) -> Tuple[str, str]:
    issue = autopilot.fetch_issue(repo, number)
    merged = [autopilot.fetch_mr_merged(mr_repo, iid) for mr_repo, iid in issue.get("mrs") or []]
    return agreement(issue, merged)


def _ask_owner(plan_path: Path, repo: str, number: int, why: str, verifier: str) -> Tuple[str, bool]:
    """File the Board question once; `(id, filed)`, `filed` False when it was already waiting."""
    ref = f"{repo}#{number}"
    item_id = f"crosscheck-{repo}-{number}".lower()
    filed = False

    def mutate(doc: Dict[str, Any]) -> None:
        nonlocal filed
        if any(row.get("id") == item_id for row in doc["waiting_on_owner"]):
            return
        chief_plan.add_question(
            doc, f"Did {ref} merge? The checks disagree.", ref=ref, item_id=item_id,
            detail=f"The lane reports it merged. verify: {verifier}. GitLab: {why}.",
            recommendation="Look at the merge request, then answer; the queue waits for this row.",
            options=["Merged::Treat it as merged and move on", "Not merged::Keep the lane on it"])
        filed = True

    chief_plan.update(plan_path, mutate)
    if filed:
        journal.log_transition(journal.journal_for_plan(plan_path), "asked",
                               f"asked: did {ref} merge? verifier unknown and {why}", ref, actor=ACTOR)
    return item_id, filed


def cmd_crosscheck(args: argparse.Namespace) -> int:
    try:
        repo, number = args.ref.rsplit("#", 1)[0], int(args.ref.rsplit("#", 1)[1])
    except (IndexError, ValueError):
        print("REFUSED=expected <repo>#<number>")
        return 1
    plan_path = Path(args.plan_file) if args.plan_file else chief_plan.plan_file()
    verifier = (args.why or "unknown")[:120]
    verdict, why = read_agreement(repo, number)
    print(f"CROSSCHECK={'asked' if verdict in (DISAGREE, UNKNOWN) else verdict} ref={args.ref} reason={why}")
    if verdict == NOT_MERGED:
        return 1
    if verdict != MERGED:
        item_id, filed = _ask_owner(plan_path, repo, number, why, verifier)
        print(f"ASKED={item_id}" + ("" if filed else " already-waiting"))
        return 1
    if args.sid:
        failure = autopilot.stop_if_live(args, args.sid)
        if failure is not None:
            print(f"STOP=unconfirmed reason={failure}")
            return 1
        print(f"STOPPED={args.sid}")
    note = f"verifier unknown ({verifier[:80]}); merge request merged, issue closed"
    failure = autopilot.mark_plan_merged(plan_path, args.ref, note, actor=ACTOR)
    if failure is not None:
        print(f"PLAN=unconfirmed reason={failure}")
        return 1
    print("PLAN=merged")
    return 0


def add_parser(sub: argparse._SubParsersAction) -> None:
    c = sub.add_parser("crosscheck", help="advance a merged lane when verify was UNKNOWN: issue + merge request")
    c.add_argument("ref", help="<repo>#<N>")
    c.add_argument("--sid", default=None, help="the finished lane's session: stopped first when still live")
    c.add_argument("--why", default=None, help="verify's REASON= line, kept on the plan note")
    c.add_argument("--plan-file", default=None)
    c.add_argument("--base-url", default=autopilot.launcher.DEFAULT_BASE_URL)
    c.set_defaults(func=cmd_crosscheck)
