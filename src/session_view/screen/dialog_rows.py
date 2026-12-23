"""The rows of a numbered-option dialog Copilot paints in a bordered box, read off a screen.

Copilot's plan dialog (:mod:`src.session_view.screen.plan_review`) and its permission
dialog (:mod:`src.session_view.screen.permission_prompt`) share one layout: a title,
a rule, a body, a numbered option list with a ``❯`` cursor on one row, then a
hint row that starts with ``↑/↓``. A long option wraps onto the next row. The
numbers are not stable, so the callers find an option by its text.
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

#: The dialog's frame and the ❯ cursor around a row's text.
FRAME = "│╭╮╰╯─┃ \u276f"
HINT_PREFIX = "\u2191/\u2193"
_OPTION_RE = re.compile(r"^(\d)\.\s*(\S.*)$")

Row = Tuple[str, bool]


def row(line: str) -> Row:
    """One screen row's text without the frame, and whether the cursor is on it."""
    return line.strip(FRAME), line.strip("│ ").startswith("\u276f")


def is_rule(line: str) -> bool:
    """Whether the row is the dialog's ``────`` rule under its title."""
    stripped = line.strip("│┃ ")
    return bool(stripped) and set(stripped) == {"\u2500"}


def hint_index(rows: List[Row]) -> Optional[int]:
    """The index of the newest hint row, ``None`` when the screen shows no dialog."""
    found = [i for i, (text, _) in enumerate(rows) if text.startswith(HINT_PREFIX)]
    return found[-1] if found else None


def option_span(rows: List[Row]) -> Tuple[int, int]:
    """``(start, end)`` of the option list: the run of non-blank rows just above the newest hint line.

    The body's own lines sit above it, split off by a blank row, so a numbered
    line in the body is never taken for an option. An empty span is ``start == end``.
    """
    found = hint_index(rows)
    end = len(rows) if found is None else found
    start = end
    for i in range(end - 1, -1, -1):
        if not rows[i][0]:
            if start < end:
                break
            continue
        start = i
    return start, end


def option_block(rows: List[Row]) -> List[Row]:
    """The rows of the option list, see :func:`option_span`."""
    start, end = option_span(rows)
    return rows[start:end]


def read_options(block: List[Row]) -> Tuple[List[Tuple[str, str]], str]:
    """``(digit, label)`` per option in screen order (a wrapped label joined) and the digit the cursor is on."""
    options: List[Tuple[str, str]] = []
    selected = ""
    for text, cursor in block:
        match = _OPTION_RE.match(text)
        if match is not None:
            options.append((match.group(1), match.group(2).strip()))
            if cursor:
                selected = match.group(1)
        elif options and text:
            digit, label = options[-1]
            options[-1] = (digit, f"{label} {text}")  # the label wrapped onto this row
    return options, selected
