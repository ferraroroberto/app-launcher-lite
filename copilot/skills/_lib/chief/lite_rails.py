"""The rails Lite's `dispatch` and `open` put in front of a new lane, and the reads they share.

What the board answer must establish (a session list read now), what the worker cap counts, and
the order of the refusals. `chief/rails.py` stays the ported, verbatim rule set; `drain` and the
read views take the unread-list check from here.
"""

from __future__ import annotations

import argparse
import json
import logging
import urllib.error
from typing import Any, Dict, Optional, Set, Tuple

import chief_managed

from . import launcher, rails

logger = logging.getLogger(__name__)

# The read that waits for a board built after it asked (`app/webapp/hot_poll.py`'s
# FRESH_DEADLINE_S, 20 s); the timeout leaves room for the answer to travel back.
FRESH_BOARD_PATH = "/api/board?fresh=1"
FRESH_BOARD_TIMEOUT = 30.0

# The drain, idle-slot and startable lines' reason for a stale copy: unknown, never free slots.
SESSIONS_STALE = "sessions-stale"


def _chief_managed_sids() -> Tuple[Optional[Set[str]], str]:
    """`(sids, error)` from the chief-managed marks: a missing file is an empty set (nothing
    dispatched yet), an unreadable one is `None` with the reason, never an empty set."""
    path = chief_managed.state_file()
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return set(), ""
    except OSError as exc:
        return None, f"{path.name} unreadable: {exc}"
    try:
        rows = json.loads(text)
    except ValueError as exc:
        return None, f"{path.name} is not JSON: {exc}"
    if not isinstance(rows, dict):
        return None, f"{path.name} is not a mapping"
    return set(rows), ""


def worker_cap_inputs(chief_settings: Dict[str, Any]) -> Tuple[int, Optional[Set[str]], str]:
    """`(cap, managed_sids, scope_error)` from the launcher's chief settings: the cap, the session
    ids the cap counts (`None` counts every live session), and why the scope is unconfirmed."""
    raw_cap = chief_settings.get("worker_cap")
    cap = int(raw_cap) if raw_cap is not None else rails.DEFAULT_WORKER_CAP
    scope, error = rails.resolve_cap_scope(chief_settings.get("worker_cap_scope"))
    if scope != "chief":
        return cap, None, error or ""
    managed_sids, error = _chief_managed_sids()
    return cap, managed_sids, error


def sessions_unread_refusal(board: Dict[str, Any]) -> Optional[str]:
    """Why the board's live lanes cannot be counted, else None.

    A session list the launcher could not read arrives as empty columns, which the rails would
    take for no live lane and every repo free, so it is a refusal at every worker cap.
    """
    live = board.get("live_sessions") or {}
    if live.get("available") is True:
        return None
    error = live.get("error")
    return "session list not read: live lanes and repo occupancy unknown" + (f" ({error})" if error else "")


def stale_board_refusal(board: Dict[str, Any]) -> Optional[str]:
    """Why the board answer cannot vouch for a lane just started, else None.

    `stale: true` is the earlier copy the launcher serves when a fresh read runs past its
    deadline (`app/webapp/hot_poll.py`, 1.5 s). A lane started since is not in it, so no age
    is allowed; an answer that does not say is not taken as fresh.
    """
    if board.get("stale") is False:
        return None
    if board.get("stale") is not True:
        return "sessions stale not ruled out: the board answer does not say it is a fresh read"
    age = board.get("age_seconds")
    copy = f"{age:g}s old" if isinstance(age, (int, float)) else "of unknown age"
    return (f"sessions stale: the Board answered with a copy {copy}, which can miss a lane just "
            f"started; retry in a few seconds")


def board_refusal(board: Dict[str, Any]) -> Optional[str]:
    """Why no lane may start on this board answer: its session list unread, or stale."""
    return sessions_unread_refusal(board) or stale_board_refusal(board)


def read_board(base_url: str) -> Dict[str, Any]:
    """`/api/board` for a decision to start a lane: a stale copy is read once more, waiting for a
    fresh build. Reads only, so the repeat starts nothing; a copy still stale stays stale here
    for `board_refusal` to refuse."""
    board = launcher._request(base_url, "/api/board")
    if sessions_unread_refusal(board) is not None or stale_board_refusal(board) is None:
        return board
    logger.info("ℹ️ chief: the Board copy is stale (age %s s); reading once more for a fresh one",
                board.get("age_seconds"))
    return launcher._request(base_url, FRESH_BOARD_PATH, timeout=FRESH_BOARD_TIMEOUT)


def _owner_asked_refusal(board: Dict[str, Any], self_sid: Optional[str]) -> Optional[str]:
    """Why an `--owner-asked` dispatch at worker cap 0 may not start its lane, else None.

    The one lane cap 0 allows needs a positive "no chief lane is live": an unreadable registry
    is a refusal, never zero (an unread or stale session list is refused before this).
    Chief lanes are counted whatever the cap scope, so a session opened by hand holds nothing.
    A lane the Board does not list yet is `owner_hold`'s to refuse.
    """
    managed_sids, error = _chief_managed_sids()
    if managed_sids is None:
        return f"worker cap 0: live chief lanes not confirmed: {error}"
    live = rails.alive_worker_count(board.get("columns") or {}, exclude_sid=self_sid, managed_sids=managed_sids)
    if live:
        return f"worker cap 0 allows one owner-asked lane at a time: {live} chief lane(s) alive"
    return None


def dispatch_rail(args: argparse.Namespace, board: Dict[str, Any], settings: Dict[str, Any]) -> Optional[str]:
    """The unread or stale list, occupied-repo, worker-cap and yolo rails for one dispatch."""
    unusable = board_refusal(board)
    if unusable is not None:
        return unusable
    worker_cap, managed_sids, scope_error = worker_cap_inputs(settings)
    if scope_error:
        # What the cap counts is unknown: refuse rather than count either way.
        return f"worker cap scope not confirmed: {scope_error}"
    columns = board.get("columns") or {}
    self_sid = rails.caller_session_id()
    if worker_cap == 0 and args.owner_asked:
        refusal = _owner_asked_refusal(board, self_sid)
        if refusal is not None:
            return refusal
        worker_cap, alive = 1, 0
    else:
        alive = rails.alive_worker_count(columns, exclude_sid=self_sid, managed_sids=managed_sids)
    return rails.refuse_dispatch(
        args.repo,
        args.mode,
        rails.repo_occupancy(columns, exclude_sid=self_sid),
        alive,
        worker_cap,
        args.yolo_confirmed,
    )


def skills_folder_check(base_url: str) -> Tuple[Optional[str], Optional[str]]:
    """`(folder, None)` when all four issue skills are found (folder None = bundled), else `(None, why)`.

    Not established is a refusal too: a lane launched on an unknown answer may have no
    `/issue-start` to run."""
    try:
        reply = launcher._request(base_url, "/api/board/chief/skills")
    except urllib.error.HTTPError as exc:
        return None, f"issue skills not confirmed: the launcher's skills check answered http-{exc.code}"
    except (TimeoutError, urllib.error.URLError, ConnectionError) as exc:
        # No answer at all: nothing about the skills, the folder or the lane was learned.
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        return None, f"issue skills unknown: the launcher did not answer ({reason}); retry once it is up"
    except ValueError as exc:
        return None, f"issue skills not confirmed: the launcher's skills check was unreadable ({exc})"
    if not reply.get("ready"):
        return None, str(reply.get("refusal") or "issue skills not confirmed: the launcher gave no reason")
    return (str(reply.get("folder")) if reply.get("source") == "skills_dir" else None), None
