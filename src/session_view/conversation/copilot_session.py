"""What a live Copilot CLI session runs and shows, for the Chat view's model
chip, context ring and Switch model sheet.

Probed live on Copilot CLI 1.0.114:

* The model is in the session's own ``events.jsonl``: ``session.start`` (and
  ``session.resume``) carry ``selectedModel``, and an in-session ``/model <id>``
  writes ``session.model_change`` with ``newModel`` the moment it applies. The
  newest of them is the model the session runs now. ``auto`` is Copilot Fusion
  picking per task, and is shown as such. ``session.start`` keeps an id it was
  launched with even when that id does not exist, so the newest record wins
  rather than the first. Copilot writes the file at the session's first
  prompt, with every record since launch, so a session nobody has prompted
  has no log: its model is its launch flag, and a switch there could not be
  confirmed, so it is refused.
* The footer under the prompt names the model, the effort and the
  context-window use, as Copilot computes it::

      ← open sidebar · Interactive · Manual Approval · / commands  · space hold to record GPT-6 Luna · Medium · (10%)

  ``(10%)`` matches ``/context``'s ``28k/272k tokens (10%)``. A narrow PTY
  cuts that line short (``MAI Code 2 Flash · M…`` at 46 columns), and then
  there is no figure on screen.
* Since 1.0.129 every model call writes ``session.usage_record``: its
  ``inputTokens`` (the prompt it sent), ``maxPromptTokens`` (the denominator
  of ``/context``'s ``42k/922k``) and ``copilotUsage.totalNanoAiu``. Calls a
  sub-agent made carry another ``accounting.sourceSessionId`` than the
  session's own (``session.start``'s ``sessionId``). The nano-AIU of every
  call, sub-agents' included, add up to the footer's ``Session: N AIC`` (0.61
  on both, probed live, resumed sessions included). The session's own last
  prompt over its limit estimates the footer's percent within about a point
  (4.3% from the log against ``/context``'s own 42.2k count, 5%): Copilot
  counts the window itself, so the footer's figure wins wherever it shows.
* A compaction writes ``session.compaction_complete`` to ``events.jsonl``; a
  figure read before it no longer describes the window.
* While a turn runs the status line starts with ``Working``, and a ``/model``
  typed then is queued (``Queued (1)``) until the turn ends, so the switch is
  refused until Copilot is back at an empty prompt.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, List, Mapping, NamedTuple, Optional, Tuple

from src.session_view.conversation.copilot_footer import footer, is_rule
from src.session_view.reading import transcript_locate

logger = logging.getLogger(__name__)

# Event type -> the field naming the model it puts the session on.
_MODEL_EVENTS = {
    "session.start": "selectedModel",
    "session.resume": "selectedModel",
    "session.model_change": "newModel",
}
# ``data.source`` of a ``session.model_change`` that subagent routing wrote.
_SUBAGENT_SOURCE = "agent"
_COMPACTION_EVENT = "session.compaction_complete"
_USAGE_EVENT = "session.usage_record"
_PREFILTER = tuple(f'"{name}"' for name in (*_MODEL_EVENTS, _COMPACTION_EVENT, _USAGE_EVENT))
_NANO_PER_CREDIT = 1e9

# Copilot's own context-window percentage, ``(10%)`` closing a footer cell
# (``(76% used)`` is the plan's, not the window's).
_CONTEXT_RE = re.compile(r"\((\d{1,3})%\)(?=\s*(?:$|[·|•]))")
# With no input box to mark the footer, only the status line's own closing
# ``· (10%)`` counts: a bare figure there can be conversation text.
_UNBOXED_CONTEXT_RE = re.compile(r"·\s*\((\d{1,3})%\)\s*$")
_WORKING_RE = re.compile(r"^\s*\S?\s*Working\b")



class _LogFacts(NamedTuple):
    """What an event log has said, up to ``offset`` bytes of it."""

    offset: int = 0
    model: Optional[str] = None
    # Epoch seconds of the last compaction that succeeded.
    compacted_at: Optional[float] = None
    # ``session.start``'s ``sessionId``: whose calls fill this window.
    own_id: Optional[str] = None
    # The session's own last call: (prompt tokens, prompt limit, epoch seconds).
    last_prompt: Optional[Tuple[int, int, float]] = None
    # Every call's nano-AIU added up; ``None`` until a call carries one.
    nano_aiu: Optional[int] = None


class LogUsage(NamedTuple):
    """What the event log says about the session's spend. ``None`` is unknown."""

    compacted_at: Optional[float]
    # The session's own last prompt over its limit, as a whole percent; ``None``
    # with no prompt since the last compaction.
    percent: Optional[int]
    ai_credits: Optional[float]


# Event logs read so far, by path. A poll reads only what was appended since,
# so a long session's log is read once in full.
_FACTS_MAX = 128
_facts: "OrderedDict[str, _LogFacts]" = OrderedDict()
_facts_lock = threading.Lock()

# Event-log lookups by launcher session id. A found log never moves; a miss is
# retried after the TTL (Copilot creates the log at the first prompt), and the
# lookup reads every session folder's sidecar, so it is not run on every poll.
_MISS_TTL_S = 10.0
_LOGS_MAX = 128
_logs: "OrderedDict[str, Tuple[Optional[Path], float]]" = OrderedDict()
_logs_lock = threading.Lock()


def event_log(session: Mapping[str, Any], fresh: bool = False) -> Optional[Path]:
    """The live Copilot session's ``events.jsonl``, or ``None`` when no single
    log matches it yet
    (:func:`~src.session_view.reading.transcript_locate.find_copilot_transcript`).
    ``fresh`` looks again past a cached miss. Blocking file IO."""
    sid = str(session.get("session_id") or "")
    now = time.monotonic()
    with _logs_lock:
        hit = _logs.get(sid)
    if sid and hit is not None and (
        hit[0] is not None or (not fresh and now - hit[1] < _MISS_TTL_S)
    ):
        return hit[0]
    path = transcript_locate.find_copilot_transcript(dict(session))
    if sid:
        with _logs_lock:
            _logs[sid] = (path, now)
            _logs.move_to_end(sid)
            while len(_logs) > _LOGS_MAX:
                _logs.popitem(last=False)
    return path


def _event_in(line: bytes) -> Optional[dict]:
    """The line's event, when it is one of the kinds read here."""
    text = line.decode("utf-8", errors="replace")
    if not any(marker in text for marker in _PREFILTER):
        return None
    try:
        event = json.loads(text)
    except ValueError:
        return None
    if not isinstance(event, dict) or not isinstance(event.get("data"), dict):
        return None
    return event


def _model_in(event: dict) -> Optional[str]:
    field = _MODEL_EVENTS.get(str(event.get("type")))
    data = event["data"]
    if not field:
        return None
    if event.get("type") == "session.model_change" and data.get("source") == _SUBAGENT_SOURCE:
        # A subagent routed to another model; the parent session never moved.
        return None
    model = data.get(field)
    return model.strip() if isinstance(model, str) and model.strip() else None


def _epoch(event: dict) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(event.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _compaction_in(event: dict) -> Optional[float]:
    if event.get("type") != _COMPACTION_EVENT or event["data"].get("success") is False:
        return None
    return _epoch(event)


def _whole(value: Any) -> Optional[int]:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


class CallUsage(NamedTuple):
    """One ``session.usage_record``'s figures, each ``None`` when not carried."""

    prompt: Optional[int]
    limit: Optional[int]
    nano_aiu: Optional[int]


def call_usage(usage: Mapping[str, Any]) -> CallUsage:
    """What one model call's ``usage`` block says it sent and cost."""
    return CallUsage(_whole(usage.get("inputTokens")), _whole(usage.get("maxPromptTokens")),
                     _whole((usage.get("copilotUsage") or {}).get("totalNanoAiu")))


def window_percent(prompt: int, limit: int) -> Optional[int]:
    """A prompt over its limit as a whole percent; ``None`` past 100."""
    share = round(100 * prompt / limit)
    return share if share <= 100 else None


def credits_of(nano_aiu: Optional[int], digits: int = 2) -> Optional[float]:
    """Nano-AIU as AI credits, or ``None`` when no call carried any."""
    return None if nano_aiu is None else round(nano_aiu / _NANO_PER_CREDIT, digits)


def _usage_in(event: dict, facts: _LogFacts) -> _LogFacts:
    """``facts`` with one ``session.usage_record`` added in."""
    usage = event["data"].get("usage")
    if not isinstance(usage, dict):
        return facts
    prompt, limit, spent = call_usage(usage)
    if spent is not None:
        facts = facts._replace(nano_aiu=(facts.nano_aiu or 0) + spent)
    source = (usage.get("accounting") or {}).get("sourceSessionId")
    at = _epoch(event)
    if source == facts.own_id and facts.own_id and prompt is not None and limit and at is not None:
        facts = facts._replace(last_prompt=(prompt, limit, at))
    return facts


def _read_log(path: Any) -> _LogFacts:
    """The log's facts, reading only the bytes appended since the last call.
    Empty when there is no log or it can't be read. Blocking file IO."""
    if not path:
        return _LogFacts()
    key = str(path)
    with _facts_lock:
        facts = _facts.get(key, _LogFacts())
    try:
        with open(key, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            if size < facts.offset:
                # A shorter file is a rewritten one: read it again from the top.
                facts = _LogFacts()
            fh.seek(facts.offset)
            chunk = fh.read(size - facts.offset)
    except OSError as exc:
        logger.info("ℹ️ copilot event log %s unreadable: %s", Path(key).parent.name[:8], exc)
        return _LogFacts()
    # A torn last line is left for the next read to finish.
    complete = chunk[: chunk.rfind(b"\n") + 1]
    for line in complete.splitlines():
        event = _event_in(line)
        if not event:
            continue
        kind = event.get("type")
        if kind == "session.start" and isinstance(event["data"].get("sessionId"), str):
            facts = facts._replace(own_id=event["data"]["sessionId"])
        if kind == _USAGE_EVENT:
            facts = _usage_in(event, facts)
        facts = facts._replace(
            model=_model_in(event) or facts.model,
            compacted_at=_compaction_in(event) or facts.compacted_at,
        )
    facts = facts._replace(offset=facts.offset + len(complete))
    with _facts_lock:
        _facts[key] = facts
        _facts.move_to_end(key)
        while len(_facts) > _FACTS_MAX:
            _facts.popitem(last=False)
    return facts


def current_model(path: Any) -> Optional[str]:
    """The model id the event log says the session runs now, or ``None``
    when no record names one or the file can't be read. Blocking file IO."""
    return _read_log(path).model


def log_usage(path: Any) -> LogUsage:
    """The session's last compaction (epoch seconds), the context percent its
    own last prompt filled and the credits every call spent, each ``None``
    when the log does not say or can't be read. Blocking file IO."""
    facts = _read_log(path)
    percent = None
    if facts.last_prompt is not None:
        prompt, limit, at = facts.last_prompt
        if facts.compacted_at is None or at > facts.compacted_at:
            percent = window_percent(prompt, limit)
    return LogUsage(facts.compacted_at, percent, credits_of(facts.nano_aiu))


def session_usage(session: Mapping[str, Any]) -> LogUsage:
    """:func:`log_usage` of the live session's own event log. Blocking file IO."""
    return log_usage(event_log(session))


def _status_line(lines: List[str]) -> Optional[str]:
    """The bottom-most non-blank row: Copilot's status line."""
    return next((line for line in reversed(lines or []) if line.strip()), None)


def context_percent(lines: List[str]) -> Optional[int]:
    """The context-window percentage Copilot's footer shows under the input box,
    or ``None`` when it is not on screen or is cut short before the figure."""
    found = footer(lines)
    pattern = _CONTEXT_RE if found.boxed else _UNBOXED_CONTEXT_RE
    for row in reversed(found.below):
        match = pattern.search(row)
        if match:
            value = int(match.group(1))
            return value if value <= 100 else None
    return None


def switch_refusal(lines: List[str]) -> Optional[str]:
    """Why ``/model`` can't be typed into this screen now, or ``None`` when
    Copilot sits at an empty prompt. The prompt is the ``❯`` row between the
    two rules above the status line; text on it would be sent with the
    command, and a running turn would queue it."""
    status = _status_line(lines)
    if status is None:
        return "Chat can't see the terminal's screen, so nothing was sent"
    if _WORKING_RE.match(status):
        return "Copilot is working: switch the model once it is back at the prompt"
    rows = [line for line in lines if line.strip()]
    for index in range(len(rows) - 2, 0, -1):
        above, row, below = rows[index - 1].strip(), rows[index], rows[index + 1].strip()
        if row.lstrip().startswith("❯") and is_rule(above) and is_rule(below):
            if row.strip()[1:].strip():
                # Also the search row of an open menu, drawn the same way.
                return "Copilot's prompt holds text or a menu is open: clear it on the terminal first"
            return None
    return "Copilot isn't at its prompt: answer what the terminal shows first"
