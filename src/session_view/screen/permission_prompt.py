"""Copilot's tool-permission dialog, read off the live terminal screen.

When a tool call needs approval Copilot paints this dialog and waits (the
event-log side is :mod:`src.transcript_flavors.copilot_permission`). Probed live
on Copilot CLI 1.0.128, 140 columns, for a shell command::

    ! Run the requested Python command · awaiting approval
    ╭────────────────────────────────────────────────────────╮
    │ Run the requested Python command                       │
    │ ────────────────────────────────────────────────────── │
    │ ╭────────────────────────────────────────────────────╮ │
    │ │ python -c "open('ran.txt','w').write('x')"         │ │
    │ ╰────────────────────────────────────────────────────╯ │
    │                                                        │
    │ Do you want to run this command?                       │
    │                                                        │
    │ ❯ 1. Yes                                               │
    │   2. Yes, and don't ask again for `python` in this directory (...) │
    │   3. No, and tell Copilot what to do differently (Esc to stop)     │
    │                                                        │
    │ ↑/↓ to navigate · enter to select · esc to cancel      │
    ╰────────────────────────────────────────────────────────╯

The title row is the request's ``intention``; a file write titles it ``Create
file`` and asks ``Do you want to create <path>?``, a URL fetch titles it ``Fetch
content from this URL.`` and lists five options. The option numbers move (the
"don't ask again" row is absent when the call cannot be approved for the
session, then ``No`` is 2), so each is found by its text. A digit on ``Yes``
answers at once, with no Enter, unlike the plan dialog. A digit on ``No, and
tell Copilot ...`` only moves the cursor and turns the row into a one-line
field; Enter on it with nothing typed denies. A terminal too short for the
dialog shows only the first option and ``pgup/pgdn view N more`` in the hint.

Only plain ``Yes`` and ``No`` are ever offered: "don't ask again" and the URL
scopes widen what Copilot may do later, which a tap never chooses.

Anything this module cannot recognise reads as "not showing", and then nothing
is typed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from src.session_view.screen.dialog_rows import (
    hint_index,
    is_rule,
    option_span,
    read_options,
    row,
)

ALLOW_LABEL = "yes"
DENY_LABEL = "no, and tell copilot"


@dataclass(frozen=True)
class PermissionPrompt:
    """The dialog as the screen shows it."""

    #: The title row: the request's ``intention``.
    title: str
    #: ``(digit, label)`` per option shown, in screen order; a wrapped label is joined.
    options: Tuple[Tuple[str, str], ...]
    #: The digit the cursor is on, ``""`` when no row shows it.
    selected: str
    #: The digit of plain "Yes", ``""`` when no option reads so.
    allow_key: str
    #: The digit of "No, and tell Copilot ...", ``""`` when no option shows it.
    deny_key: str


def _title(lines: List[str], above: int) -> str:
    """The title row of the dialog whose body ends at row ``above``: the row over the rule under it."""
    for i in range(above - 1, 0, -1):
        if is_rule(lines[i]):
            return row(lines[i - 1])[0]
    return ""


def parse_prompt(lines: List[str]) -> Optional[PermissionPrompt]:
    """The permission dialog on this screen, or ``None`` when it isn't showing."""
    rows = [row(line) for line in lines]
    hint = hint_index(rows)
    if hint is None:
        return None
    start, end = option_span(rows)
    options, selected = read_options(rows[start:end])
    if not options:
        return None
    title = _title(lines, start)
    if not title:
        return None
    allow = deny = ""
    for digit, label in options:
        low = label.lower().strip()
        if not allow and low == ALLOW_LABEL:
            allow = digit
        elif not deny and low.startswith(DENY_LABEL):
            deny = digit
    return PermissionPrompt(title, tuple(options), selected, allow, deny)


def shows(prompt: PermissionPrompt, intention: str) -> bool:
    """Whether the dialog is the one for a request with this ``intention``.

    A request with no intention matches nothing: nothing then ties the screen to
    the log. A title that wrapped is its first row, so the intention may run on past it.
    """
    wanted = " ".join(intention.split()).lower()
    seen = " ".join(prompt.title.split()).lower()
    return bool(wanted) and bool(seen) and wanted.startswith(seen)


def allow_keys(prompt: PermissionPrompt) -> List[Tuple[str, bool]]:
    """The keystrokes that allow the call once: a digit on "Yes" answers at once."""
    return [(prompt.allow_key, False)]


def deny_cursor_keys(prompt: PermissionPrompt) -> List[Tuple[str, bool]]:
    """The first half of a deny: the digit that puts the cursor on "No, and tell Copilot ..."."""
    return [(prompt.deny_key, False)]


def deny_submit_keys() -> List[Tuple[str, bool]]:
    """The second half: Enter on the open, empty field denies with no note."""
    return [("\r", False)]
