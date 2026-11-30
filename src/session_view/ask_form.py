"""Copilot's ``ask_user`` form on the live terminal screen: what one field shows,
and the next write that brings it to an answer.

The form as Copilot CLI 1.0.117 draws it (one tab per field when there are
several)::

     Copilot needs information.
     Plan lunch
     [Dish]  Sides   Notes
     Dish:
     ❯ Pizza
       Soup
       Other (type your answer)
     ↑/↓ select · enter accept · tab next · ctrl+d decline · esc cancel

- Every choice list ends in an "Other" row. With the cursor on it a text box
  opens below the hint line.
- A digit does nothing. Ctrl+N / Ctrl+P walk the cursor and stop at both ends;
  several in one write all count. The cursor starts on the default, which a
  single-choice list marks with a ``✓`` in the cursor's column once the cursor
  has left it.
- Space toggles a multi-choice row (``✓`` / ``•``) and defaults start ticked.
  The Other box's text is part of a multi-choice answer even when the cursor
  has left its row, where it is out of sight.
- Enter accepts the field and moves to the next; on the last it submits.
- Ctrl+U empties a text box. ``@``, ``/`` and ``!`` are plain text in it. A box
  shows four rows, so of a long answer only the end is on screen.

Nothing is assumed about where the cursor or the ticks are: each write is
worked out from the screen, and Enter follows only once the screen shows the
answer. A screen that does not plainly show the field reads as ``None``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import FrozenSet, List, Optional

from src.transcript_flavors.ask_user_question import (
    MULTI,
    NUMBER,
    SINGLE,
    TEXT,
    AskField,
    AskForm,
    Target,
    squash,
)

CURSOR_DOWN = "\x0e"
CURSOR_UP = "\x10"
CLEAR_BOX = "\x15"
TOGGLE = " "
ENTER = "\r"

_ANCHOR = "Copilot needs information."
_FOOTER = "enter accept"
_PLACEHOLDER = squash("Type your answer...")
_ROW_RE = re.compile(r"^ (❯|✓| ) (\S.*)$")
_TICK_RE = re.compile(r"^([✓•])\s+(.*)$")
_OTHER = squash("Other (type your answer")
# A visible end shorter than this is too little to recognise a long answer by.
_TAIL_MIN = 40


@dataclass(frozen=True)
class Screen:
    """One field as the terminal shows it: the cursor's row (the Other row is
    ``len(labels)``), the ticked rows, and the text box's visible text without
    whitespace (``None``: no box on screen)."""

    cursor: Optional[int] = None
    ticked: FrozenSet[int] = frozenset()
    box: Optional[str] = None


def read_form(lines: List[str], form: AskForm, index: int) -> Optional[Screen]:
    """Field ``index`` as the screen shows it, or ``None`` when the screen does
    not plainly show that field: another field's tab, a scrolled timeline, a
    clipped list, or no form at all."""
    anchors = [i for i, line in enumerate(lines) if line.strip() == _ANCHOR]
    if not anchors:
        return None
    body = [line.rstrip() for line in lines[anchors[-1] + 1:]]
    foot = next((i for i in range(len(body)) if _FOOTER in _hint(body, i)), None)
    if foot is None:
        return None
    f, top = form.fields[index], body[:foot]
    shown = squash("".join(top))
    if len(form.fields) > 1 and f"[{squash(f.title)}]" not in shown:
        return None
    if f.kind in (TEXT, NUMBER):
        box = _box(top)
        return Screen(box=box) if box is not None and squash(f.title) in shown else None
    return _read_rows(f, top, body[foot:])


def _hint(body: List[str], i: int) -> str:
    """Row ``i`` joined with the next when it starts the form's hint line,
    which wraps on a narrow terminal; otherwise ``""``."""
    if body[i].lstrip().startswith(("↑/↓", _FOOTER)):
        return " ".join(line.strip() for line in body[i:i + 2])
    return ""


def _is_rule(line: str) -> bool:
    text = line.strip()
    return len(text) > 3 and set(text) == {"─"}


def _box(lines: List[str]) -> Optional[str]:
    """The text of the first ``❯`` line between two rules."""
    for i in range(1, len(lines)):
        if not lines[i].strip().startswith("❯") or not _is_rule(lines[i - 1]):
            continue
        held = [lines[i].strip()[1:]]
        for below in lines[i + 1:]:
            if _is_rule(below):
                text = squash("".join(held))
                return "" if text == _PLACEHOLDER else text
            held.append(below)
    return None


def _rows_of(top: List[str], count: int) -> Optional[List[List[str]]]:
    """The last ``count`` list rows as ``[cursor mark, text]``."""
    rows: List[List[str]] = []
    for line in top:
        m = _ROW_RE.match(line)
        if m is not None:
            rows.append([m.group(1), m.group(2)])
        elif rows:
            rows[-1][1] += line     # a long label's wrapped rest
    return rows[-count:] if len(rows) >= count else None


def _read_rows(f: AskField, top: List[str], bottom: List[str]) -> Optional[Screen]:
    other = len(f.labels)
    rows = _rows_of(top, other + 1)
    if rows is None:
        return None
    cursors, ticked = [], set()
    for i, (mark, text) in enumerate(rows):
        if f.kind == MULTI:
            m = _TICK_RE.match(text)
            if m is None:
                return None
            if m.group(1) == "✓":
                ticked.add(i)
            text = m.group(2)
        seen = squash(text)
        if not (seen.startswith(_OTHER) if i == other else seen == squash(f.labels[i])):
            return None
        if mark == "❯":
            cursors.append(i)
    if len(cursors) != 1:
        return None
    return Screen(cursor=cursors[0], ticked=frozenset(ticked), box=_box(bottom))


def _holds(box: Optional[str], text: str) -> bool:
    """Whether the box shows ``text``; of a long one only the end is visible."""
    if box is None:
        return False
    want = squash(text)
    return box == want or (len(box) >= _TAIL_MIN and want.endswith(box))


def _walk(at: int, to: int) -> str:
    return CURSOR_DOWN * (to - at) if to >= at else CURSOR_UP * (at - to)


def _retype(screen: Screen, text: str) -> str:
    return (CLEAR_BOX if screen.box else "") + text


def box_settled(f: AskField, target: Target, screen: Screen) -> bool:
    """Whether a multi-choice field's Other box is on screen and holds what the
    answer wants (nothing, when the answer has no typed part)."""
    return (f.kind == MULTI and screen.cursor == len(f.labels)
            and _holds(screen.box, target.text or ""))


def next_write(f: AskField, target: Target, screen: Screen, settled: bool) -> Optional[str]:
    """The next write that brings the screen closer to ``target``, or ``None``
    when it shows exactly that and Enter may follow.

    ``settled``: the Other box of a multi-choice field was already seen holding
    what the answer wants (:func:`box_settled`).
    """
    text = target.text or ""
    if f.kind in (TEXT, NUMBER):
        return None if _holds(screen.box, text) else _retype(screen, text)
    cursor, other = screen.cursor or 0, len(f.labels)
    if f.kind == SINGLE:
        row = other if target.text is not None else next(iter(target.rows))
        if cursor != row:
            return _walk(cursor, row)
        return None if target.text is None or _holds(screen.box, text) else _retype(screen, text)
    wrong = sorted((screen.ticked - {other}) ^ target.rows)
    if wrong:
        return _walk(cursor, wrong[0]) + TOGGLE
    if target.text is None and settled:
        return CURSOR_UP if cursor == other else None
    if cursor != other:
        return _walk(cursor, other)
    if not _holds(screen.box, text):
        return _retype(screen, text)
    return None if target.text is not None else CURSOR_UP
