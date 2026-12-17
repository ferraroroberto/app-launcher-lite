"""What a Board session card says about itself: its issue, one line, what it needs, its merge request.

``summary`` rides on every live Copilot card and is built only from facts the
launcher already reads: the event log's newest turn (:mod:`src.board.copilot_status`'s
sibling reader, :mod:`src.transcript_flavors.copilot_turn`), the folder-trust name, the
lane's active-issue marker and the open merge request on that marker's branch. No
model call. The card's ``status`` stays the closed set in :mod:`src.board.card_status`.

A line that cannot be established is ``None`` and the card says "no summary":
an unreadable or empty log, a turn with no assistant text yet, or text that
belongs to an earlier turn than the newest prompt is never shown as current.

The event log is read once per change of the file. :func:`turn_facts` keys its
answer on the file's ``(size, mtime_ns)``, so a poll over an unchanged log costs
one ``stat`` and no read or parse; the line itself is composed from those facts
and the card's status on every poll, which is cheap.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.agents import agent_of
from src.board import card_status as cs
from src.board import tail_cache
from src.board.transcript import _EXCHANGE_TAIL_BYTES
from src.session_view import copilot_session
from src.transcript_flavors import ask_user_question
from src.transcript_flavors.copilot_plan import PendingPlan, pending_plan
from src.transcript_flavors.copilot_turn import turn_end_from_text

logger = logging.getLogger(__name__)

TONE_DOING = "doing"
TONE_STOPPED = "stopped"

# One line on a phone: long enough for a sentence, short enough not to need a second row.
LINE_CAP = 160
NEEDS_CAP = 200
_CACHE_MAX = 256

# Statuses where the agent is in a turn or about to be, so its newest text says what it is doing.
_DOING = frozenset({cs.WORKING, cs.TOOL_PENDING, cs.WAITING_ON_TASK})
# A lane a prompt holds open reads `working` to the hooks and `awaiting-decision` to the Board.
_PARKED = _DOING | {cs.AWAITING_DECISION}
# A clean stop with nothing asked of the owner: the agent's last words, not an alarm.
_RESTING = frozenset({cs.IDLE, cs.IDLE_FINISHED})

_MARKDOWN_RE = re.compile(r"[*_`#>]+|^\s*[-+]\s+|^\s*\d+[.)]\s+", re.MULTILINE)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


@dataclass(frozen=True)
class TurnFacts:
    """What the newest turn of an event log establishes; ``None`` fields are unknown."""

    #: Newest assistant text with no later prompt after it.
    text: Optional[str] = None
    #: The ``ask_user`` message a turn is left waiting on.
    question: Optional[str] = None
    #: A failed turn's recorded reason, when Copilot wrote one.
    error: Optional[str] = None
    #: What a permission prompt still open in this turn asks to do, e.g. ``Update file mathy.py``.
    permission: Optional[str] = None
    #: The plan a plan-mode turn ended on, still waiting for approval.
    plan: Optional[PendingPlan] = None


_UNKNOWN = TurnFacts()

# path -> ((size, mtime_ns), facts); newest last, so eviction drops the least recently read.
_FACTS: "OrderedDict[str, Tuple[Tuple[int, int], TurnFacts]]" = OrderedDict()
_FACTS_LOCK = threading.Lock()


def clear() -> None:
    """Drop every remembered turn."""
    with _FACTS_LOCK:
        _FACTS.clear()


def _fingerprint(path: str) -> Optional[Tuple[int, int]]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def turn_facts(path: Any) -> Optional[TurnFacts]:
    """The newest turn's facts for an event log, read once per change of the file.

    ``None`` when the file is not there, cannot be read or is empty: unknown,
    never an empty summary.
    """
    if not path:
        return None
    key = str(path)
    stamp = _fingerprint(key)
    if stamp is None:
        return None
    with _FACTS_LOCK:
        held = _FACTS.get(key)
        if held is not None and held[0] == stamp:
            _FACTS.move_to_end(key)
            return held[1]
    raw = tail_cache.read_tail(key, _EXCHANGE_TAIL_BYTES)
    if not raw:
        return None
    facts = facts_from_text(raw.decode("utf-8", errors="replace"))
    with _FACTS_LOCK:
        _FACTS[key] = (stamp, facts)
        _FACTS.move_to_end(key)
        while len(_FACTS) > _CACHE_MAX:
            _FACTS.popitem(last=False)
    return facts


def facts_from_text(tail: str) -> TurnFacts:
    """The facts an ``events.jsonl`` tail already read establishes."""
    turn = turn_end_from_text(tail)
    ask = ask_user_question.pending_ask(tail)
    form = ask_user_question.form_from_arguments(ask["arguments"]) if ask else None
    question = form.message.strip() if form is not None and form.message.strip() else None
    return TurnFacts(
        text=_newest_text(tail), question=question, error=turn.error, permission=_open_permission(tail),
        plan=pending_plan(tail))


def _open_permission(tail: str) -> Optional[str]:
    """What the newest permission prompt asks, while no answer and no later prompt followed it.

    Copilot logs ``permission.requested`` and, once a person answers,
    ``permission.completed``. The hooks cover no such moment, so a lane held on one
    still reads ``working``. Only the file's base name is kept: a path or a shell
    command line is neither short enough for a phone row nor safe to repeat.
    """
    for line in reversed(tail.splitlines()):
        if "permission." not in line and "user.message" not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type") if isinstance(event, dict) else None
        if kind in ("user.message", "permission.completed"):
            return None
        if kind != "permission.requested":
            continue
        data = event.get("data")
        request = data.get("permissionRequest") if isinstance(data, dict) else None
        if not isinstance(request, dict):
            return None
        what = str(request.get("intention") or request.get("kind") or "").strip()
        name = os.path.basename(str(request.get("fileName") or "").replace("\\", "/"))
        return _clip(f"{what} {name}".strip(), NEEDS_CAP) or None
    return None


def _newest_text(tail: str) -> Optional[str]:
    """The newest assistant text, unless a prompt came after it.

    A sub-agent's own messages are its parent's task call, so they are skipped: a
    sub-agent's event carries ``parentToolCallId`` or, as probed on Copilot CLI 1.0.117, a top-level ``agentId``.
    Autopilot ends a turn with a ``task_complete`` call whose ``summary`` is the
    reply, often the turn's only text. A prompt newer than the text means the
    text answered an earlier turn, so the answer is unknown.
    """
    for line in reversed(tail.splitlines()):
        # Most lines are model and tool payloads: skip them before parsing.
        if "user.message" not in line and "assistant.message" not in line and "task_complete" not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue  # the torn first line of a tail, or a torn last write
        data = event.get("data") if isinstance(event, dict) else None
        if not isinstance(data, dict) or data.get("parentToolCallId") or event.get("agentId"):
            continue
        kind = event.get("type")
        if kind == "user.message":
            return None
        text = _event_text(kind, data)
        if text:
            return text
    return None


def _event_text(kind: Any, data: Mapping[str, Any]) -> str:
    if kind == "assistant.message":
        return str(data.get("content") or "").strip()
    if kind == "tool.execution_start" and data.get("toolName") == "task_complete":
        args = data.get("arguments")
        return str(args.get("summary") or "").strip() if isinstance(args, dict) else ""
    return ""


def _clip(text: str, cap: int) -> str:
    text = text.strip()
    if len(text) <= cap:
        return text
    return text[: cap - 1].rstrip() + "…"


def gist(text: str) -> str:
    """The message's first sentence on one line, markdown stripped and capped."""
    for raw in text.splitlines():
        line = _MARKDOWN_RE.sub("", raw).strip()
        if line:
            first = _SENTENCE_END_RE.split(line, maxsplit=1)[0]
            return _clip(first, LINE_CAP)
    return ""


def compose(
    status: str, facts: Optional[TurnFacts], *, folder_trust: str = "",
) -> Dict[str, Optional[str]]:
    """``tone``, ``line`` and ``needs`` for one card; each ``None`` when it cannot be established.

    Only a card's own facts decide: a status that says nothing about a turn
    (``unknown``) and a log nobody could read both give no line.
    """
    out: Dict[str, Optional[str]] = {"tone": None, "line": None, "needs": None}
    if folder_trust:
        # The dialog fires no hook and writes no log line, so the folder's name is the whole fact.
        out.update(
            tone=TONE_STOPPED, line="Stopped: the folder is not trusted yet",
            needs=_clip(f"Trust the folder {folder_trust}", NEEDS_CAP),
        )
        return out
    entry = cs.CARD_STATUSES.get(status)
    if entry is None or status == cs.UNKNOWN:
        return out
    facts = facts or _UNKNOWN
    text = gist(facts.text) if facts.text else ""
    out["tone"] = TONE_DOING if status in _DOING else TONE_STOPPED
    if status in _PARKED and facts.permission:
        out.update(
            tone=TONE_STOPPED, line=f"Waiting for permission: {facts.permission}",
            needs="Approve or deny it in the session",
        )
    elif status in _PARKED and facts.question:
        # `ask_user` keeps the turn open, so no turn end ever re-stamps the card.
        out.update(tone=TONE_STOPPED, line="Waiting for your answer", needs=_clip(facts.question, NEEDS_CAP))
    elif status in _PARKED and facts.plan:
        # `exit_plan_mode` keeps the turn open like `ask_user`: the lane sits at the approval dialog.
        out.update(
            tone=TONE_STOPPED, line="Plan ready for your review",
            needs=_clip(" ".join(facts.plan.summary.split()), NEEDS_CAP))
    elif status in _DOING:
        out["line"] = text or None
    elif status == cs.TURN_FAILED:
        out["line"] = "Stopped: the turn failed" + (f" ({_clip(facts.error, 120)})" if facts.error else "")
        out["needs"] = "Send the message again"
    elif status == cs.AWAITING_DECISION:
        out["line"] = f"Stopped: {text}" if text else None
    elif status == cs.STALLED:
        out["line"] = f"Last said: {text}" if text else None
    elif status in _RESTING:
        out["line"] = f"Last said: {text}" if text else None
    else:  # awaiting-input: a clean stop an open issue keeps from reading as done
        out["line"] = f"Stopped: {text}" if text else None
    if out["line"] is None:
        out["tone"] = None
    return out


def plan_of(status: str, facts: Optional[TurnFacts]) -> Optional[Dict[str, str]]:
    """``{"id", "summary"}`` of the plan a parked lane waits on, ``None`` when it waits on none.

    A permission prompt or a question on the same turn is what the screen shows, so
    those win, as in :func:`compose`: the card never offers an approval the terminal is not showing.
    """
    if status not in _PARKED or facts is None or facts.plan is None or facts.permission or facts.question:
        return None
    return {"id": facts.plan.call_id, "summary": facts.plan.summary}


def lane_issue(
    session_id: str, active_rows: Mapping[str, Any],
) -> Optional[Dict[str, Any]]:
    """The active-issue marker this session owns, as ``repo``, ``number`` and ``branch``."""
    if not session_id:
        return None
    for row in active_rows.values():
        if isinstance(row, dict) and row.get("owner_session_id") == session_id:
            return {
                "repo": str(row.get("repo") or ""),
                "number": row.get("number"),
                "branch": str(row.get("branch") or ""),
            }
    return None


def merge_request_for(
    issue: Optional[Mapping[str, Any]], open_requests: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """The open merge request on the marker's branch in its repo, ``None`` when there is none.

    The source branch is the whole join: a title or an issue number would be a guess.
    """
    if not issue or not issue.get("branch"):
        return None
    repo = str(issue["repo"]).lower()
    for pr in open_requests:
        if (
            str(pr.get("repo") or "").lower() == repo
            and pr.get("source_branch") == issue["branch"]
            and pr.get("url")
        ):
            return {"number": pr.get("number"), "url": pr.get("url")}
    return None


def annotate(
    cards: List[Dict[str, Any]],
    state_rows: Mapping[str, Mapping[str, Any]],
    active_rows: Mapping[str, Any],
    open_requests: List[Dict[str, Any]],
) -> None:
    """Stamp every live Copilot card with its ``summary``, in place.

    A card with no session id (an external one) or another agent's gets none:
    the client draws nothing for it rather than "no summary".
    """
    for card in cards:
        sid = str(card.get("session_id") or "")
        if not sid or agent_of(card) != "copilot":
            continue
        row = state_rows.get(str(card.get("state_sid") or "")) or {}
        # Only `agentStop` records a transcript path, so a lane's first turn has none while it works.
        facts = turn_facts(row.get("transcript_path") or copilot_session.event_log(card))
        issue = lane_issue(sid, active_rows)
        mr = merge_request_for(issue, open_requests)
        summary = compose(
            str(card.get("status") or ""), facts, folder_trust=str(card.get("folder_trust") or ""))
        summary["ref"] = f"{issue['repo']}#{issue['number']}" if issue and issue["repo"] else None
        summary["mr"] = mr
        summary["plan"] = plan_of(str(card.get("status") or ""), facts)
        card["summary"] = summary
