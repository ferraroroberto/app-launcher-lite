"""Copilot's ``ask_user`` tool, for the Chat pane: what it asked, how it ended,
and what a valid answer is. Pure; the terminal side is
:mod:`src.session_view.screen.ask_form`.

Shapes probed on Copilot CLI 1.0.117:

- The call is ``{"message", "requestedSchema": {"properties": {...}}}``. A
  field is ``string`` with ``enum`` (+ ``enumNames``) or ``oneOf`` (``const`` /
  ``title``), ``array`` with ``items.enum`` or ``items.anyOf``, ``boolean``,
  plain ``string``, or ``number`` / ``integer``. ``required`` is dropped: an
  empty text or number is accepted.
- ``tool.execution_complete`` says how it ended in
  ``toolTelemetry.properties.elicitation_action`` (``accept`` / ``decline`` /
  ``cancel``); ``success`` is true for all three.
- ``human_response.recorded``, written just before it, carries the accepted
  values by field key in ``response.content``.
- Under autopilot Copilot declines the question itself within a second, with
  no ``human_response.recorded``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from src.transcript_flavors.copilot_turn import event_owner

TOOL_NAME = "ask_user"

MESSAGE_CAP = 4_000
TITLE_CAP = 200
DESCRIPTION_CAP = 600
LABEL_CAP = 300
MAX_FIELDS = 12
MAX_OPTIONS = 20
# A sanity ceiling far above a real typed answer, so a runaway client cannot
# flood the form. The session-host paces a long write in small chunks.
FREE_TEXT_MAX = 20_000
# A recorded answer shows the typed text in full, beside any ticked labels.
ANSWER_CAP = FREE_TEXT_MAX + 2_000

SINGLE, MULTI, TEXT, NUMBER = "single", "multi", "text", "number"
_OUTCOMES = {"accept": "answered", "decline": "declined", "cancel": "cancelled"}
_NUMBER_RE = re.compile(r"[+-]?\d+(\.\d+)?")


class AnswerError(ValueError):
    """The answer does not fit the question; worded for the reader."""


@dataclass(frozen=True)
class AskField:
    """One field of the form: ``values`` are what the agent receives for each
    of ``labels``, in the order both the card and the terminal list them."""

    key: str
    title: str
    description: str
    kind: str
    labels: Tuple[str, ...] = ()
    values: Tuple[Any, ...] = ()
    default: Any = None


@dataclass(frozen=True)
class AskForm:
    """``fields`` is empty when the card cannot represent the form."""

    message: str
    fields: Tuple[AskField, ...] = ()


@dataclass(frozen=True)
class Target:
    """What one field must show before Enter: 0-based rows, and the text its
    box must hold (``None``: the box is not part of the answer)."""

    rows: FrozenSet[int] = frozenset()
    text: Optional[str] = None


def squash(text: str) -> str:
    """Text without whitespace: the terminal wraps anywhere."""
    return "".join(text.split())


# --- Reading the call --------------------------------------------------------

def _pairs(spec: Dict[str, Any]) -> Optional[List[Tuple[Any, Any]]]:
    """``(label, value)`` for each option, or ``None`` for another shape."""
    listed = spec.get("oneOf", spec.get("anyOf"))
    if isinstance(listed, list):
        return [(o.get("title") or o.get("const"), o.get("const")) if isinstance(o, dict) else (None, None)
                for o in listed]
    values = spec.get("enum")
    names = spec.get("enumNames")
    if not isinstance(values, list):
        return None
    if names is None:
        names = values
    if not isinstance(names, list) or len(names) != len(values):
        return None
    return list(zip(names, values))


def _options(spec: Any) -> Optional[Tuple[Tuple[str, ...], Tuple[str, ...]]]:
    """``(labels, values)`` of a choice list, or ``None`` for another shape."""
    pairs = _pairs(spec) if isinstance(spec, dict) else None
    if not pairs or len(pairs) > MAX_OPTIONS:
        return None
    if any(not isinstance(x, str) or not x.strip() for pair in pairs for x in pair):
        return None
    labels = tuple(label for label, _ in pairs)
    # Two rows that read the same cannot be told apart on the screen.
    if len({squash(x) for x in labels}) != len(labels) or any(len(x) > LABEL_CAP for x in labels):
        return None
    return labels, tuple(value for _, value in pairs)


def _field(key: str, spec: Any) -> Optional[AskField]:
    """One schema property as a field, or ``None`` when the card can't show it."""
    if not isinstance(spec, dict):
        return None
    title, about = spec.get("title") or key, spec.get("description") or ""
    if not isinstance(title, str) or not isinstance(about, str):
        return None
    if not title.strip() or len(title) > TITLE_CAP:
        return None
    about, default, kind = about[:DESCRIPTION_CAP], spec.get("default"), spec.get("type")
    if kind == "boolean":
        return AskField(key, title, about, SINGLE, ("Yes", "No"), (True, False), default)
    if kind in ("number", "integer"):
        return AskField(key, title, about, NUMBER, default=default)
    if kind == "string" and not any(k in spec for k in ("enum", "oneOf", "anyOf")):
        return AskField(key, title, about, TEXT, default=default)
    if kind not in ("string", "array"):
        return None
    options = _options(spec if kind == "string" else spec.get("items"))
    if options is None:
        return None
    return AskField(key, title, about, SINGLE if kind == "string" else MULTI, *options, default)


def form_from_arguments(arguments: Any) -> Optional[AskForm]:
    """The call's form, or ``None`` when the arguments are not an object. A
    form with any field the card cannot represent has no fields at all, so it
    is never answered in part."""
    if not isinstance(arguments, dict):
        return None
    raw = arguments.get("message")
    message = raw.strip()[:MESSAGE_CAP] if isinstance(raw, str) else ""
    schema = arguments.get("requestedSchema")
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict) or not 1 <= len(props) <= MAX_FIELDS:
        return AskForm(message)
    fields = [_field(str(key), spec) for key, spec in props.items()]
    known = tuple(f for f in fields if f is not None)
    if len(known) != len(fields) or len({squash(f.title) for f in known}) != len(known):
        return AskForm(message)
    return AskForm(message, known)


def _position(f: AskField, value: Any) -> Optional[int]:
    """The 1-based option ``value`` is, or ``None``."""
    for i, known in enumerate(f.values, start=1):
        if type(known) is type(value) and known == value:
            return i
    return None


def _card_default(f: AskField) -> Any:
    """The default as the card holds it: 1-based picks, or the box's text."""
    if f.kind == SINGLE:
        hit = _position(f, f.default)
        return [hit] if hit else []
    if f.kind == MULTI:
        wanted = f.default if isinstance(f.default, list) else []
        return [n for n in (_position(f, v) for v in wanted) if n]
    if f.default is None or isinstance(f.default, (dict, list, bool)):
        return ""
    return str(f.default)[:FREE_TEXT_MAX]


def form_for_card(form: AskForm) -> Dict[str, Any]:
    """The JSON the card draws."""
    return {
        "message": form.message,
        "fields": [
            {"title": f.title, "description": f.description, "kind": f.kind,
             "options": list(f.labels), "default": _card_default(f)}
            for f in form.fields
        ],
    }


# --- How it ended ------------------------------------------------------------

def outcome_from_result(data: Any) -> Optional[str]:
    """``answered`` / ``declined`` / ``cancelled`` from a
    ``tool.execution_complete``, or ``None`` when it does not say."""
    telemetry = data.get("toolTelemetry") if isinstance(data, dict) else None
    props = telemetry.get("properties") if isinstance(telemetry, dict) else None
    action = props.get("elicitation_action") if isinstance(props, dict) else None
    return _OUTCOMES.get(action) if isinstance(action, str) else None


def answers_from_content(form: AskForm, content: Any) -> List[Optional[Dict[str, Any]]]:
    """One answer per field: ``{"picked": [n, ...], "text": str}``, ``None``
    for a field left empty. A value that is none of the options is typed text."""
    content = content if isinstance(content, dict) else {}
    out: List[Optional[Dict[str, Any]]] = []
    for f in form.fields:
        value = content.get(f.key)
        values = value if isinstance(value, list) else [] if value is None else [value]
        picked = [n for n in (_position(f, v) for v in values) if n]
        typed = [str(v).strip() for v in values if _position(f, v) is None]
        text = ", ".join(t for t in typed if t)[:ANSWER_CAP]
        out.append({"picked": sorted(picked), "text": text} if picked or text else None)
    return out


# --- The calls still waiting -------------------------------------------------

def pending_asks(tail: str) -> List[Dict[str, Any]]:
    """``{"id", "arguments"}`` of every ``ask_user`` call an ``events.jsonl``
    tail leaves waiting, the one on screen first.

    Copilot shows the oldest of several parallel calls, and the next only once
    that one is answered (probed on 1.0.129), so keys typed for a later one
    would land in the first one's form. A prompt or an abort after a call
    closes it. A sub-agent's events (:func:`event_owner`) are not the session's:
    neither its prompt nor its own call counts.
    """
    waiting: Dict[str, Any] = {}
    for line in tail.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue  # the torn first line of a tail, or a torn last write
        data = event.get("data") if isinstance(event, dict) else None
        if not isinstance(data, dict) or event_owner(event):
            continue
        kind = event.get("type")
        if kind in ("user.message", "abort"):
            waiting.clear()
        elif kind == "tool.execution_start" and data.get("toolName") == TOOL_NAME:
            waiting[str(data.get("toolCallId") or "")] = data.get("arguments")
        elif kind == "tool.execution_complete":
            waiting.pop(str(data.get("toolCallId") or ""), None)
    return [{"id": call_id, "arguments": arguments} for call_id, arguments in waiting.items() if call_id]


def pending_ask(tail: str) -> Optional[Dict[str, Any]]:
    """The waiting call the terminal is showing, or ``None``."""
    return next(iter(pending_asks(tail)), None)


# --- Checking an answer ------------------------------------------------------

def clean_typed(raw: Any) -> str:
    """Typed text safe to send as keys: line breaks kept (Copilot takes a ``\\n``
    as a new line, not a submit), a tab as a space, and no other control
    character, which the terminal would read as a key."""
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return "".join(c for c in text if c == "\n" or c.isprintable()).strip()


def _typed(raw: Any, i: int, *, blank_ok: bool = False) -> str:
    """Field ``i``'s typed text, cleaned and length-checked."""
    text = clean_typed(raw)
    if not text and not blank_ok:
        raise AnswerError(f"the typed answer for question {i} is empty")
    if len(text) > FREE_TEXT_MAX:
        raise AnswerError(f"the typed answer for question {i} is over {FREE_TEXT_MAX} characters")
    return text


def _rows(picks: Any, count: int, i: int) -> FrozenSet[int]:
    ok = isinstance(picks, list) and all(
        isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= count for n in picks
    )
    if not ok or len(set(picks)) != len(picks):
        raise AnswerError(f"question {i} has an option out of range")
    return frozenset(n - 1 for n in picks)


def _target(f: AskField, answer: Any, i: int, lone: bool) -> Target:
    if not isinstance(answer, dict):
        raise AnswerError(f"answer {i} is not an object")
    if f.kind in (TEXT, NUMBER):
        text = _typed(answer.get("text"), i, blank_ok=not lone)
        if f.kind == NUMBER and text and not _NUMBER_RE.fullmatch(text):
            raise AnswerError(f"the answer for question {i} must be a number")
        return Target(text=text)
    rows = _rows(answer.get("options") or [], len(f.labels), i)
    has_text = answer.get("text") is not None
    if f.kind == SINGLE and len(rows) + has_text != 1:
        raise AnswerError(f"pick one option or type an answer for question {i}")
    if not rows and not has_text:
        raise AnswerError(f"pick at least one option or type an answer for question {i}")
    return Target(rows=rows, text=_typed(answer["text"], i) if has_text else None)


def targets(form: AskForm, answers: Any) -> List[Target]:
    """One target per field, from ``{"options": [n, ...], "text": str}`` each.
    Raises :class:`AnswerError` before a single key is built: a malformed
    answer must never become a half-typed one."""
    if not form.fields:
        raise AnswerError("this question can only be answered in the terminal")
    if not isinstance(answers, list) or len(answers) != len(form.fields):
        raise AnswerError(f"expected {len(form.fields)} answer(s)")
    lone = len(form.fields) == 1
    return [_target(f, a, i, lone) for i, (f, a) in enumerate(zip(form.fields, answers), start=1)]
