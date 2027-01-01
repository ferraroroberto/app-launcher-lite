"""The needs-you split for a Copilot CLI card.

The Claude Code split (:func:`src.board.live.transcript._refine_waiting_status`)
reads tool calls out of Claude's transcript shape. A Copilot ``events.jsonl``
has none of them, so that split found nothing and turned every Copilot turn
end into ``awaiting-input``: a lane still running a background shell, a lane
whose turn failed and a finished session all read "needs you". This split
reads Copilot's own event log instead
(:mod:`src.transcript_flavors.copilot_turn`).

A transcript that cannot be read is ``unknown``: a turn end with no evidence
is not a claim that a person is needed.

The hook row itself can be missing (pruned after a day, or the hook never ran)
while the session sits at its prompt. Its event log still says whether its turn
is over, so :func:`status_row` stands in for the row from there.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from src.agents import agent_of
from src.board.cards import card_status as cs
from src.session_view.conversation import copilot_session
from src.transcript_flavors.copilot_turn import ASK_TOOL, read_turn_end


def status_row(sess: Dict[str, Any], row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The row a live session's card status is read from: ``row``, or for a Copilot session
    whose ``row`` cannot say, one built from its event log. Blocking file IO."""
    if agent_of(sess) != "copilot":
        return row
    if row is None or row.get("status") not in cs.HOOK_STAMPS:
        path = copilot_session.event_log(sess)
        turn = read_turn_end(path)
        if turn is None or turn.ended is None:
            return row
        return {
            "agent": "copilot",
            "status": cs.NEEDS_YOU_STAMP if turn.ended else cs.WORKING,
            "transcript_path": str(path),
            "updated_at": turn.at,
        }
    if row["status"] == cs.NEEDS_YOU_STAMP and not os.path.isfile(row.get("transcript_path") or ""):
        path = copilot_session.event_log(sess)
        return {**row, "transcript_path": str(path)} if path is not None else row
    return row


def copilot_waiting_status(transcript_path: Any) -> str:
    """The card value for a Copilot ``needs-you`` stamp."""
    turn = read_turn_end(transcript_path)
    if turn is None:
        return cs.UNKNOWN
    if turn.failed:
        return cs.TURN_FAILED
    if ASK_TOOL in turn.pending_tools:
        return cs.AWAITING_DECISION  # a question on screen waits on a person, whatever else runs
    if turn.background_pending:
        return cs.WAITING_ON_TASK
    if turn.pending_tools:
        return cs.TOOL_PENDING
    return cs.IDLE_FINISHED
