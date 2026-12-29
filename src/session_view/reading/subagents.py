"""The sub-agents one Copilot session launched, and each one's own conversation.

Copilot writes a sub-agent's events into the session's own ``events.jsonl``,
between the main agent's. :func:`src.transcript_flavors.copilot.event_owner`
says which agent wrote an event; this module keeps the list of sub-agents the
log has started (``subagent.started``, then ``subagent.completed`` or
``subagent.failed``), names their keys for the main chat's page to pass over
(:func:`known_keys`) and serves four readers:

* :func:`main_conversation` takes a page's entries and leaves out every one a
  known sub-agent wrote, putting the agent's id and status on the main agent's
  ``task`` call instead (the chat's launch line). An entry whose agent the log
  never started stays in, and is logged once.
* :func:`session_activity` is the chat strip's line, sub-agents included.
* :func:`list_subagents` is the chat's list, in the order the main agent
  made the launching calls.
* :func:`subagent_conversation` reads one agent's prompt, steps and replies,
  and what its own lines say about its model, context and spend. It is read
  only for the agent the owner opened; its lines are kept for the few last
  opened, so a live read costs what the file appended.

The list is kept per file and grows with it: a read scans only the bytes
appended since the last one, and only a line naming ``"subagent.`` is parsed,
so a live chat's tick costs what it appended. Deliberately not on the
session-host import closure: a webapp-only reader.
"""

from __future__ import annotations

import json
import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

from src.session_view.reading.subagent_facts import agent_facts
from src.session_view.reading.transcript import (
    inline_diffs,
    still_written,
    transcript_activity,
)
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
#: Sub-agent conversations whose lines are kept: the open one and the last few.
_CONVERSATIONS_MAX = 4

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

    def keys(self) -> FrozenSet[str]:
        return frozenset(self.agents) | frozenset(self.by_call)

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


def known_keys(path: Any) -> FrozenSet[str]:
    """Every key a started sub-agent's own events may carry: what the main
    chat's page passes over. Raises ``OSError``."""
    return _catch_up(Path(str(path))).keys()


def list_subagents(path: Any) -> List[Dict[str, Any]]:
    """Every sub-agent the log has started, in launching-call order. Raises ``OSError``
    when the file cannot be read."""
    return _catch_up(Path(str(path))).in_launch_order()


def session_activity(path: Any, *, flavor: str = "copilot", now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The chat strip's line: the main agent's own turn
    (:func:`transcript_activity`), and while a sub-agent runs, how many do.

    A background sub-agent outlives the main agent's reply, so the session is
    working while one runs, by the same freshness rule as a turn: an
    interrupted one never logs its end. Costs a ``stat`` while the file is
    unchanged. ``None`` when the log cannot say."""
    p = Path(str(path))
    try:
        index = _catch_up(p)
        mtime = p.stat().st_mtime
    except OSError:
        return None
    activity = transcript_activity(p, flavor=flavor, now=now, skip=index.keys())
    running = [agent for agent in index.agents.values() if agent.status is SubagentStatus.RUNNING]
    if not running or not still_written(mtime, now):
        return activity
    count = len(running)
    return {
        # The prompt can lie further back than one read goes; the launch then dates the line.
        **(activity or {"since": running[0].started_at, "actions": None}),
        "last": f"{count} sub-agent{'' if count == 1 else 's'} running",
        "working": True,
    }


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


@dataclass
class _Conversation:
    """One agent's own lines, read up to ``scanned``."""

    agent: _Agent
    scanned: int
    lines: List[Line] = field(default_factory=list)
    kept: int = 0
    #: Where the agent's last own line ends: it moves only when the agent writes.
    rev: int = 0
    partial: bool = False


_CONVERSATIONS: "OrderedDict[Tuple[str, str], _Conversation]" = OrderedDict()
_CONVERSATIONS_LOCK = threading.Lock()


def _own_keys(agent: _Agent) -> FrozenSet[str]:
    return frozenset(k for k in (agent.agent_id, agent.call_id) if k)


def _read_on(path: Path, talk: _Conversation) -> None:
    """Take in the agent's lines appended since the last read, within the
    byte bounds. A torn last line waits for the next read."""
    needles = [k.encode("utf-8") for k in _own_keys(talk.agent)]
    with open(path, "rb") as handle:
        handle.seek(talk.scanned)
        for raw in handle:
            if not raw.endswith(b"\n"):
                return
            if talk.scanned - talk.agent.start >= CONVERSATION_READ_CEILING or talk.kept >= CONVERSATION_BYTE_CAP:
                talk.partial = True
                return
            if any(n in raw for n in needles):
                talk.lines.append((talk.scanned, raw.decode("utf-8", errors="replace")))
                talk.kept += len(raw)
                talk.rev = talk.scanned + len(raw)
            talk.scanned += len(raw)


def _settled_until(entries: List[Entry], rev: int) -> int:
    """The offset from which entries may still change: the first step still
    waiting for its result, else the end of what the agent wrote."""
    return next((int(e["offset"]) for e in entries
                 if e.get("kind") == "tool_call" and e.get("result") is None), rev)


def agent_keys(path: Any, key: str) -> Optional[FrozenSet[str]]:
    """The keys the agent's own events carry (the builder's ``only``), or
    ``None`` when the log started no such agent. Raises ``OSError``."""
    agent = _catch_up(Path(str(path))).find(key)
    return None if agent is None else _own_keys(agent)


def subagent_conversation(path: Any, key: str, *, after: int = 0, rev: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """One sub-agent by its id or its launching call's id: its ``agent``
    summary with what its log carries (:func:`agent_facts`), the ``entries``
    from offset ``after`` (echoed) on, ``tail`` (entries from there may still change:
    the next read's ``after``), ``rev`` (the next read's ``rev``) and
    ``partial`` (the read stopped at its byte bounds).

    ``{"changed": False}`` when the agent wrote nothing since ``rev``.
    ``None`` when the log started no such agent; raises ``OSError`` when it
    cannot be read."""
    p = Path(str(path))
    agent = _catch_up(p).find(key)
    if agent is None:
        return None
    memo = (str(p), agent.agent_id)
    with _CONVERSATIONS_LOCK:
        talk = _CONVERSATIONS.get(memo)
        # A rewritten file starts a new index, so its agent is another object.
        if talk is None or talk.agent is not agent:
            talk = _CONVERSATIONS[memo] = _Conversation(agent, agent.start)
        _CONVERSATIONS.move_to_end(memo)
        while len(_CONVERSATIONS) > _CONVERSATIONS_MAX:
            _CONVERSATIONS.popitem(last=False)
        _read_on(p, talk)
        if rev is not None and rev == talk.rev:
            return {"changed": False}
        lines, now, partial = list(talk.lines), talk.rev, talk.partial
    entries = copilot_entries(lines, only=_own_keys(agent))
    tail = _settled_until(entries, now)
    return {
        "changed": True, "agent": {**agent.summary(), **agent_facts(lines, partial=partial)},
        "entries": inline_diffs([e for e in entries if int(e["offset"]) >= after]),
        "after": after, "tail": tail, "rev": now, "partial": partial,
    }
