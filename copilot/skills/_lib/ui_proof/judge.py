"""`ui_proof judge`: a fresh model reads the proof page before merge, and `merge` reads its record.

The launcher's proof judge (`src/board/proof_judge.py`) answers
`POST /api/board/proof/{repo}/{mr}/judge` with `ok`, `doubt` (its doubts listed)
or `not_judged` (its reason), and stores that verdict, so the Board never judges
the same merge request again. It reads only the primary checkout's `.proof/`, so
a worktree lane's page is published there first.

A judge is a model call with images that takes minutes, so it runs as its own
step and leaves a record: `.proof/<MR>/judge.json`, one round per call, each
bound to the sha256 of the page it judged. `chief_ops.py merge` reads only that
record (`evaluate`), so a page rebuilt after a verdict counts as not judged.

Rounds are capped: after `MAX_DOUBT_ROUNDS` doubts the merge goes ahead as
`doubt-unresolved`, so a lane never stalls on a judge it cannot satisfy. A doubt
the lane shows to be a false positive is recorded with its evidence as
`disputed`. `not_judged` (launcher or hub down, report unreadable) lets the
merge through and is always shown as itself, never as `ok`.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import urllib.error
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import gate_evidence
import gitlab_namespace
import lite_webapp
from fleet_core import hooks_state

from ui_proof import store

RECORD_NAME = "judge.json"
OK, DOUBT, NOT_JUDGED, DISPUTED = "ok", "doubt", "not_judged", "disputed"
DOUBT_UNRESOLVED, NOT_RUN, UNKNOWN = "doubt-unresolved", "not_run", "unknown"
# Fleet-config's cap: three doubt rounds, then merge with the doubt shown.
MAX_DOUBT_ROUNDS = 3
# The launcher gives the model hub 300 s and Copilot, its fallback, 300 s more; GitLab reads come on top.
ROUTE_TIMEOUT_S = 660.0
# A dispute's evidence is a computed-style or geometry line, not an essay.
_EVIDENCE_MAX = 500

Ask = Callable[[str, int, int], Any]


@dataclass
class Reading:
    """What `merge` makes of the record: the state, whether it blocks, and the lines to print."""

    state: str
    blocks: bool = False
    unknown: bool = False
    lines: List[str] = field(default_factory=list)


def unreadable(why: str) -> Reading:
    return Reading(UNKNOWN, unknown=True, lines=[f"JUDGE={UNKNOWN}", f"JUDGE_REASON={why}"])


def page_sha(folder: Path) -> Optional[str]:
    try:
        return hashlib.sha256((folder / store.PAGE_NAME).read_bytes()).hexdigest()
    except OSError:
        return None


def load_rounds(folder: Path) -> Optional[List[dict]]:
    """The recorded rounds, `[]` when there is no record, `None` when it cannot be read."""
    path = folder / RECORD_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return None
    rounds = data.get("rounds") if isinstance(data, dict) else None
    if not isinstance(rounds, list) or not all(isinstance(r, dict) for r in rounds):
        return None
    return rounds


def _save_rounds(folders: List[Path], rounds: List[dict]) -> None:
    text = json.dumps({"rounds": rounds}, indent=2)
    for folder in folders:
        hooks_state.atomic_write_text(folder / RECORD_NAME, text)


def _doubt_lines(r: dict) -> List[str]:
    return [f"DOUBT={' '.join(str(d).split())}" for d in r.get("doubts") or []]


def evaluate(folder: Path) -> Reading:
    """The reading of `.proof/<MR>/judge.json` against the page as it is now."""
    sha = page_sha(folder)
    rounds = load_rounds(folder)
    if sha is None or rounds is None:
        return unreadable(f"{'the proof page' if sha is None else RECORD_NAME} could not be read")
    last = rounds[-1] if rounds else None
    if last is None or last.get("page_sha256") != sha:
        why = "never judged" if last is None else "the page changed since it was judged"
        return Reading(NOT_RUN, blocks=True, lines=[f"JUDGE={NOT_RUN}", f"JUDGE_REASON={why}"])
    state = last.get("state")
    n = sum(1 for r in rounds if r.get("state") == DOUBT)
    counted = f"JUDGE_ROUNDS={n}/{MAX_DOUBT_ROUNDS}"
    if state == OK:
        return Reading(OK, lines=["JUDGE=ok"])
    if state == NOT_JUDGED:
        return Reading(NOT_JUDGED, lines=["JUDGE=not_judged", f"JUDGE_REASON={last.get('reason') or 'not given'}"])
    if state == DISPUTED:
        return Reading(DISPUTED, lines=["JUDGE=disputed", f"JUDGE_EVIDENCE={last.get('evidence') or ''}"])
    if state == DOUBT and n >= MAX_DOUBT_ROUNDS:
        return Reading(DOUBT_UNRESOLVED, lines=[f"JUDGE={DOUBT_UNRESOLVED}", counted, *_doubt_lines(last)])
    if state == DOUBT:
        return Reading(DOUBT, blocks=True, lines=["JUDGE=doubt", counted, *_doubt_lines(last)])
    return unreadable(f"a round in {RECORD_NAME} has state {state!r}")


def _ask_launcher(repo_name: str, mr: int, issue: int) -> Any:
    path = f"/api/board/proof/{urllib.parse.quote(repo_name)}/{mr}/judge"
    return lite_webapp.request(gitlab_namespace.DEFAULT_BASE_URL, path, method="POST",
                               body={"issue": issue}, timeout=ROUTE_TIMEOUT_S)


def _round_from(reply: Any) -> dict:
    reply = reply if isinstance(reply, dict) else {}
    verdict = reply.get("verdict") if isinstance(reply.get("verdict"), dict) else {}
    state = reply.get("state")
    if state not in (OK, DOUBT, NOT_JUDGED):
        return {"state": NOT_JUDGED, "reason": f"the launcher answered state {state!r}"}
    out = {"state": state}
    for key in ("doubts", "reason", "summary", "criteria_met", "criteria_total"):
        if verdict.get(key) not in (None, "", []):
            out[key] = verdict[key]
    return out


def _call(repo_name: str, mr: int, issue: int, ask: Optional[Ask]) -> dict:
    try:
        return _round_from((ask or _ask_launcher)(repo_name, mr, issue))
    except urllib.error.HTTPError as exc:
        return {"state": NOT_JUDGED, "reason": f"the launcher's judge route answered HTTP {exc.code}"}
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return {"state": NOT_JUDGED, "reason": f"the launcher gave no verdict ({type(exc).__name__})"}


def _folders(repo: Path, mr: int) -> Tuple[Optional[Path], Optional[Path]]:
    local, primary = store.proof_root(repo), store.primary_root(repo)
    return (local / str(mr) if local else None), (primary / str(mr) if primary else None)


def _record_folders(local: Path, primary: Optional[Path]) -> List[Path]:
    """Where the record is written: this checkout's folder, and the primary's when it is another one."""
    if primary is None or not (primary / store.PAGE_NAME).is_file() or primary.resolve() == local.resolve():
        return [local]
    return [local, primary]


def _issue_from_index(repo: Path, mr: int) -> Optional[int]:
    issue = store.index_row(repo, mr).get("issue")
    return issue if isinstance(issue, int) and not isinstance(issue, bool) and issue > 0 else None


def _printed(folder: Path) -> Tuple[int, List[str]]:
    reading = evaluate(folder)
    lines = list(reading.lines)
    if reading.state == DOUBT:
        lines.append("NEXT=fix each doubt in this branch, capture and build the page again, then judge again; "
                     'a false positive: `ui_proof judge --dispute "<computed-style or geometry evidence>"`')
    return (1 if reading.blocks or reading.unknown else 0), lines + [f"JUDGE_RECORD={folder / RECORD_NAME}"]


def run(repo: Path, repo_name: str, mr: int, issue: Optional[int],
        ask: Optional[Ask] = None) -> Tuple[int, List[str]]:
    """Judge `.proof/<MR>/` now: `(exit, lines)`; 0 the merge may go ahead, 1 a doubt to fix, 2 not judged at all."""
    local, primary = _folders(repo, mr)
    if local is None or not (local / store.PAGE_NAME).is_file():
        return 2, ["JUDGE=not_run", f"REASON=no .proof/{mr}/index.html in this checkout; run `ui_proof build` first"]
    issue = issue or _issue_from_index(repo, mr)
    if not issue:
        return 2, ["JUDGE=not_run", "REASON=no issue number: pass --issue, or build the page with --issue"]
    # The launcher reads only the primary's store: an unpublished page would be stored as `not_judged`.
    published, line = store.publish(repo, mr)
    if not published:
        return 2, [line, "JUDGE=not_run", "REASON=the page could not be published to the primary checkout"]
    sha = page_sha(local)
    # The marker keeps the lane from being compacted while it waits.
    with gate_evidence.inflight_marker(repo, "the proof judge"):
        result = _call(repo_name, mr, issue, ask)
    rounds = load_rounds(local) or []
    rounds.append({"utc": store.utc_now(), "page_sha256": sha, "issue": issue, **result})
    _save_rounds(_record_folders(local, primary), rounds)
    code, lines = _printed(local)
    return code, [line, *lines]


def dispute(repo: Path, mr: int, evidence: str) -> Tuple[int, List[str]]:
    """Record the lane's evidence that the last doubt is a false positive; `merge` then passes it."""
    evidence = " ".join(evidence.split())[:_EVIDENCE_MAX]
    local, primary = _folders(repo, mr)
    if local is None or not (local / store.PAGE_NAME).is_file():
        return 2, ["JUDGE=not_run", f"REASON=no .proof/{mr}/index.html in this checkout"]
    rounds = load_rounds(local)
    last = rounds[-1] if rounds else None
    if not evidence:
        return 2, ["JUDGE=not_disputed", "REASON=the evidence is empty"]
    if last is None or last.get("state") != DOUBT or last.get("page_sha256") != page_sha(local):
        return 2, ["JUDGE=not_disputed", "REASON=the last round on this page is not a doubt; judge it first"]
    rounds.append({"utc": store.utc_now(), "page_sha256": last["page_sha256"], "state": DISPUTED,
                   "doubts": last.get("doubts") or [], "evidence": evidence})
    _save_rounds(_record_folders(local, primary), rounds)
    return _printed(local)
