"""`chief_ops.py leftovers`: the sweep as app-launcher-lite reads it, in JSON.

The Board removes finished lane worktrees and lists the rest. It asks here, so
the classes stay `chief_sweep.py`'s, the scope and the merge-request lookup stay
`lite_sweep.py`'s and a removal stays `worktree_claim.remove_worktree`.

stdin is `{"sessions": [<session rows>] | null, "keep": [<paths>]}`: the launcher
passes the live sessions it holds, and null means they were not read. `--apply`
never removes a `keep` path, the owner's Keep. stdout is one JSON line:
`{"ok": true, "findings": [...]}`, `{"ok": true, "held": <reason|null>}` for
`--check`, or `{"ok": false, "error": "..."}` (exit 1).

Two things are stricter than `sweep`, because nobody is watching: only `finished`
is ever removed, and a state file that is there but unreadable fails the whole
call instead of reading as "no lane holds anything".
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import active_issue
import chief_managed
import git_run
import gitlab_namespace
import issue_host
import worktree_claim

from . import chief_sweep, launcher, lite_sweep

FORGE_TIMEOUT_S = 60
# The classes whose rows reach the Board, so only they cost an issue read.
LISTED = (chief_sweep.HAS_WORK, chief_sweep.UNKNOWN)


class Unreadable(Exception):
    """A fact the sweep needs could not be read; nothing may be removed."""


def rows_checked(path: Path) -> Dict[str, Any]:
    """The state file's rows: `{}` when it is absent, `Unreadable` when it is broken."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise Unreadable(f"{path.name} could not be read ({type(exc).__name__})") from exc
    if not isinstance(data, dict):
        raise Unreadable(f"{path.name} is not a JSON object")
    return data


def session_dirs(cards: Sequence[Mapping[str, Any]], root: Path) -> List[str]:
    """Every spelling of each live session's folder, the one under `root` included.

    The projects folder can be a link to another drive, and the classifier
    compares folders by text.
    """
    real_root = os.path.realpath(root)
    found: List[str] = []
    for card in cards:
        cwd = card.get("project_dir")
        if not (card.get("alive") and cwd):
            continue
        real = os.path.realpath(str(cwd))
        spellings = [str(cwd), real]
        with contextlib.suppress(ValueError):  # another drive: not under root
            inside = os.path.relpath(real, real_root)
            if not inside.startswith(".."):
                spellings.append(os.path.join(str(root), inside))
        found.extend(os.path.normcase(os.path.abspath(s)) for s in spellings)
    return found


def _lookups(cards: Optional[List[Mapping[str, Any]]], root: Path) -> Dict[str, Any]:
    return {
        "dirs": None if cards is None else session_dirs(cards, root),
        "markers": rows_checked(active_issue.state_file()),
        "session_ids": None if cards is None else chief_sweep.live_session_ids(cards),
        "pr_lookup": lite_sweep.forge_lookup,
        "managed": rows_checked(chief_managed.state_file()),
    }


def issue_facts(path: Path, number: int) -> Tuple[str, Optional[str]]:
    """`(open|closed|unknown, closed at)` of the issue `path`'s origin remote holds."""
    res = git_run.run_git(["-C", str(path), "remote", "get-url", "origin"])
    remote = res.stdout.strip() if res.returncode == 0 else ""
    project = issue_host.parse_owner_repo(remote)
    if not project:
        return "unknown", None
    github = issue_host.detect_host(remote) == "github"
    try:
        if github:
            out = git_run.run_gh(["issue", "view", str(number), "--repo", project, "--json", "state,closedAt"],
                                 timeout=FORGE_TIMEOUT_S, stdin=subprocess.DEVNULL)
        else:
            out = launcher.run_glab(["issue", "view", str(number), "--repo", project, "--output", "json"],
                                    host=gitlab_namespace.resolve_host(remote_url=remote))
        if out.returncode != 0:
            return "unknown", None
        data = json.loads(out.stdout or "")
        state = {"opened": "open", "open": "open", "closed": "closed"}.get(str(data["state"]).lower(), "unknown")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return "unknown", None
    return state, data.get("closedAt" if github else "closed_at")


def _row(finding: chief_sweep.Finding) -> Dict[str, Any]:
    match = chief_sweep.WORKTREE_RE.match(finding.name)
    number = int(match.group("number")) if match else None
    listed = finding.cls in LISTED or finding.outcome.startswith("STAYS")
    issue, closed_at = issue_facts(finding.path, number) if listed and number is not None else ("none", None)
    return {
        "name": finding.name, "path": str(finding.path), "cls": finding.cls,
        "evidence": finding.evidence, "outcome": finding.outcome,
        "repo": match.group("repo") if match else None, "number": number,
        "issue": issue, "closed_at": closed_at,
    }


def _spelled(path: object) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def read_pass(root: Path, cards: Optional[List[Mapping[str, Any]]], apply: bool,
              keep: Sequence[str] = ()) -> List[Dict[str, Any]]:
    """Every in-scope worktree under `root`; with `apply`, the finished ones removed first."""
    lookups = _lookups(cards, root)
    findings, _outside = lite_sweep.split_scope(
        chief_sweep.scan(root, **lookups), lite_sweep.lite_repos(lookups["managed"], lookups["markers"]))
    if apply:
        # The teardown prints its own lines; stdout is the caller's JSON.
        kept = {_spelled(p) for p in keep}
        with contextlib.redirect_stdout(sys.stderr):
            chief_sweep.apply_findings(
                [f for f in findings if f.cls == chief_sweep.FINISHED and _spelled(f.path) not in kept],
                lambda wt: worktree_claim.remove_worktree(wt))
    return [_row(f) for f in findings]


def holder(path: Path, cards: Optional[List[Mapping[str, Any]]]) -> Optional[str]:
    """Why `path` may not be removed now, or None when nothing holds it."""
    if cards is None:
        return "Can't tell whether it is in use right now."
    lookups = _lookups(cards, path.parent)
    found = chief_sweep.classify_worktree(path, **lookups)
    # A marker of unproven liveness ends the classifier before it looks at the
    # sessions, so they are asked again without the markers.
    bare = chief_sweep.classify_worktree(path, **{**lookups, "markers": {}})
    for finding in (found, bare):
        if finding.cls == chief_sweep.IN_USE:
            return f"In use: {finding.evidence}"
    if found.cls == chief_sweep.UNKNOWN and bare.cls != chief_sweep.UNKNOWN:
        return f"Can't tell whether it is in use: {found.evidence}"
    return None


def cmd_leftovers(args: argparse.Namespace) -> int:
    try:
        asked = json.loads(sys.stdin.read() or "{}")
        sessions = asked.get("sessions")
        cards = None if sessions is None else [c for c in sessions if isinstance(c, dict) and c.get("session_id")]
        if args.check:
            answer: Dict[str, Any] = {"held": holder(Path(args.check), cards)}
        else:
            root = Path(args.root) if args.root else launcher.REPOS_ROOT
            answer = {"findings": read_pass(root, cards, args.apply, asked.get("keep") or [])}
    except (Unreadable, OSError, ValueError, AttributeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, **answer}))
    return 0


def add_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("leftovers", help="the sweep in JSON, for app-launcher-lite's Board")
    parser.add_argument("--root", default=None, help="folder holding the <repo>-wt-<N> dirs")
    parser.add_argument("--apply", action="store_true", help="remove the finished ones, nothing else")
    parser.add_argument("--check", default=None, metavar="PATH", help="why one worktree may not be removed now")
    parser.set_defaults(func=cmd_leftovers)
