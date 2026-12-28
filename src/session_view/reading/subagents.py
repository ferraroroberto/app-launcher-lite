"""The sub-agents one Copilot session launched, and each one's own conversation.

Copilot writes a sub-agent's events into the session's own ``events.jsonl``,
between the main agent's. :func:`src.transcript_flavors.copilot.event_owner`
says which agent wrote an event; this module keeps the list of sub-agents the
log has started (``subagent.started``, then ``subagent.completed`` or
``subagent.failed``) and serves three readers:

* :func:`main_conversation` takes a page's entries and leaves out every one a
  known sub-agent wrote, putting the agent's id and status on the main agent's
  ``task`` call instead (the chat's launch line). An entry whose agent the log
  never started stays in, and is logged once.
* :func:`list_subagents` is the chat's list, in the order the main agent
  made the launching calls.
* :func:`subagent_conversation` reads one agent's prompt, steps and replies.

The list is kept per file and grows with it: a read scans only the bytes
appended since the last one, and only a line naming ``"subagent.`` is parsed,
so a live chat's tick costs what it appended. Deliberately not on the
session-host import closure: a webapp-only reader.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

from src.transcript_flavors._shared import Entry, Line
from src.transcript_flavors.copilot import copilot_entries, event_owner

logger = logging.getLogger(__name__)

#: The most of the file one sub-agent's read walks from where the agent started.
#: Matches the transcript page's real-bytes ceiling.
CONVERSATION_READ_CEILING = 16 * 1024 * 1024
#: The most of an agent's own lines one read keeps: the transcript page's byte cap.
CONVERSATION_BYTE_CAP = 2 * 1024 * 1024
#: Files whose list is kept; a chat reads one or two at a time.
_MEMO_MAX = 32

_MARKER = b'"subagent.'
# The main agent's launching call: its line gives the list its order, the
# order the launch lines show (sub-agents started together log
# ``subagent.started`` in any order). Copilot writes compact JSON.
_LAUNCH_MARKERS = (b'"toolName":"task"', b'"toolName": "task"')


class SubagentStatus(StrEnum):
    """Every value a sub-agent's ``status`` may hold."""

    #: ``subagent.started`` is in the log and neither end line is yet.
    RUNNING = "running"
    #: ``subagent.completed`` closed it.
    DONE = "done"
    #: ``subagent.failed`` closed it.
    FAILED = "failed"


_STATUS = {"subagent.completed": SubagentStatus.DONE, "subagent.failed": SubagentStatus.FAILED}


@dataclass
class _Agent:
    agent_id: str
    call_id: str
    name: str
    agent: str
    description: str
    mode: str
    start: int
    started_at: Any
    status: SubagentStatus = SubagentStatus.RUNNING
    ended_at: Any = None

    def summary(self) -> Dict[str, Any]:
        return {
            "id": self.agent_id, "call_id": self.call_id, "name": self.name,
            "agent": self.agent, "description": self.description, "mode": self.mode,
            "status": self.status.value, "started_at": self.started_at, "ended_at": self.ended_at,
        }


@dataclass
class _Index:
    scanned: int = 0
    agents: Dict[str, _Agent] = field(default_factory=dict)  # agentId → agent
    by_call: Dict[str, str] = field(default_factory=dict)    # launching call id → agentId
    launched_at: Dict[str, int] = field(default_factory=dict)  # launching call id → its line's offset
    unknown_logged: Set[str] = field(default_factory=set)

    def find(self, key: str) -> Optional[_Agent]:
        return self.agents.get(key) or self.agents.get(self.by_call.get(key, ""))

    def in_launch_order(self) -> List[Dict[str, Any]]:
        ordered = sorted(self.agents.values(), key=lambda a: self.launched_at.get(a.call_id, a.start))
        return [agent.summary() for agent in ordered]


_MEMO: Dict[str, _Index] = {}
_LOCK = threading.Lock()


def _event(index: _Index, offset: int, raw: bytes) -> None:
    try:
        obj = json.loads(raw)
    except ValueError:
        return
    if not isinstance(obj, dict):
        return
    kind = obj.get("type")
    data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
    agent_id = str(obj.get("agentId") or "")
    call_id = str(data.get("toolCallId") or "")
    if kind == "tool.execution_start" and call_id and not event_owner(obj):
        index.launched_at[call_id] = offset
    elif kind == "subagent.started" and (agent_id or call_id):
        key = agent_id or call_id
        index.agents[key] = _Agent(
            agent_id=key, call_id=call_id,
            name=str(data.get("agentDisplayName") or data.get("agentName") or "sub-agent"),
            agent=str(data.get("agentName") or ""), description=str(data.get("agentDescription") or ""),
            mode=str(data.get("executionMode") or "sync"), start=offset, started_at=obj.get("timestamp"),
        )
        if call_id:
            index.by_call[call_id] = key
    elif kind in _STATUS:
        found = index.find(agent_id) or index.find(call_id)
        if found is not None:
            found.status = _STATUS[str(kind)]
            found.ended_at = obj.get("timestamp")


def _catch_up(path: Path) -> _Index:
    """The file's list, scanned forward to its last complete line."""
    key = str(path)
    size = path.stat().st_size
    with _LOCK:
        index = _MEMO.get(key)
        if index is None or size < index.scanned:
            index = _MEMO[key] = _Index()
            while len(_MEMO) > _MEMO_MAX:
                _MEMO.pop(next(iter(_MEMO)))
        if size == index.scanned:
            return index
        with open(path, "rb") as handle:
            handle.seek(index.scanned)
            pos = index.scanned
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break  # a partial last line: read again once it completes
                if _MARKER in raw or any(m in raw for m in _LAUNCH_MARKERS):
                    _event(index, pos, raw)
                pos += len(raw)
            index.scanned = pos
        return index


def list_subagents(path: Any) -> List[Dict[str, Any]]:
    """Every sub-agent the log has started, in launching-call order. Raises ``OSError``
    when the file cannot be read."""
    return _catch_up(Path(str(path))).in_launch_order()


def main_conversation(path: Any, entries: List[Entry]) -> Tuple[List[Entry], List[Dict[str, Any]]]:
    """``(entries, subagents)``: ``entries`` without what a known sub-agent
    wrote, each launch line carrying its agent's ``subagent`` summary, and the
    session's sub-agents. Raises ``OSError`` when the file cannot be read.

    Entries are copied where they change: a page's entries may be the page
    cache's own."""
    p = Path(str(path))
    index = _catch_up(p)
    kept: List[Entry] = []
    for entry in entries:
        owner = entry.get("subagent")
        if owner:
            if index.find(str(owner)) is not None:
                continue
            if owner not in index.unknown_logged:
                index.unknown_logged.add(str(owner))
                logger.info("ℹ️ sub-agent %s in %s has no subagent.started line; its entries stay in the "
                            "main conversation", str(owner)[:8], p.parent.name[:8])
            kept.append(entry)
            continue
        launch = entry.get("launch")
        agent = index.find(str(launch.get("call_id") or "")) if isinstance(launch, dict) else None
        kept.append({**entry, "subagent_launch": agent.summary()} if agent is not None else entry)
    return kept, index.in_launch_order()


def _agent_lines(path: Path, agent: _Agent) -> Tuple[List[Line], bool]:
    """The agent's own lines from where it started, and whether the read
    stopped before the end of the file."""
    needles = [k.encode("utf-8") for k in (agent.agent_id, agent.call_id) if k]
    lines: List[Line] = []
    kept = 0
    with open(path, "rb") as handle:
        handle.seek(agent.start)
        offset = agent.start
        for raw in handle:
            if offset - agent.start >= CONVERSATION_READ_CEILING or kept >= CONVERSATION_BYTE_CAP:
                return lines, True
            if raw.endswith(b"\n") and any(n in raw for n in needles):
                lines.append((offset, raw.decode("utf-8", errors="replace")))
                kept += len(raw)
            offset += len(raw)
    return lines, False


def subagent_conversation(path: Any, key: str) -> Optional[Dict[str, Any]]:
    """One sub-agent's ``agent`` summary, ``entries`` and ``partial`` (the read
    stopped at its byte bounds), by its id or its launching call's id. ``None``
    when the log started no such agent; raises ``OSError`` when it cannot be read."""
    p = Path(str(path))
    agent = _catch_up(p).find(key)
    if agent is None:
        return None
    lines, partial = _agent_lines(p, agent)
    keys: FrozenSet[str] = frozenset(k for k in (agent.agent_id, agent.call_id) if k)
    return {"agent": agent.summary(), "entries": copilot_entries(lines, only=keys), "partial": partial}
