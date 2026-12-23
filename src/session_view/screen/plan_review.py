"""Copilot's "Plan Ready for Review" dialog, read off the live terminal screen.

In plan mode Copilot ends a plan with this dialog and waits on it (the event-log
side is :mod:`src.transcript_flavors.copilot_plan`). Probed live on Copilot CLI
1.0.128, 130 columns::

    ╭────────────────────────────────────────────────────╮
    │ Plan Ready for Review                              │
    │ ────────────────────────────────────────────────── │
    │  - Check hello.txt doesn't already exist           │
    │  - Create hello.txt containing  hi                 │
    │                                                    │
    │ ❯ 1. Accept plan and continue in Interactive execution mode (...)   │
    │   (recommended)                                    │
    │   2. Accept plan and continue in Autopilot execution mode           │
    │   3. Exit to Interactive execution mode without running the plan    │
    │   4. Suggest changes                               │
    │ ↑/↓ to navigate · enter to select · ctrl+e to show full plan · esc  │
    ╰────────────────────────────────────────────────────╯

The numbers are **not stable**: the option the model recommends is listed first
(its ``recommendedAction``), so "Accept ... Interactive" was 1 in one run and 3 in
another. Each option is therefore found by its own text, never by a fixed digit.
A digit only moves the cursor; Enter submits the highlighted option. On "Suggest
changes", typed text replaces the label in place and Enter submits it as feedback.

Anything this module cannot recognise reads as "not showing", and then nothing
is typed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from src.session_view.screen.dialog_rows import option_block, read_options, row

TITLE = "Plan Ready for Review"
# The one accept that keeps Copilot's per-action permission prompts: the
# autopilot accept would let the plan run unattended, which a tap never chooses.
APPROVE_LABEL = ("accept plan", "interactive")
REFINE_LABEL = "suggest changes"

#: The longest note typed, as one line: Copilot's field is a single line too.
NOTE_MAX = 500


@dataclass(frozen=True)
class PlanReview:
    """The dialog as the screen shows it."""

    #: ``(digit, label)`` per option, in screen order; a wrapped label is joined.
    options: Tuple[Tuple[str, str], ...]
    #: The digit the cursor is on, ``""`` when no row shows it.
    selected: str
    #: The digit of "Accept ... Interactive", ``""`` when no option reads so.
    approve_key: str
    #: The digit of "Suggest changes", ``""`` when no option reads so.
    refine_key: str


def parse_prompt(lines: List[str]) -> Optional[PlanReview]:
    """The plan dialog on this screen, or ``None`` when it isn't showing."""
    rows = [row(line) for line in lines]
    try:
        start = max(i for i, (text, _) in enumerate(rows) if text == TITLE)
    except ValueError:
        return None
    options, selected = read_options(option_block(rows[start + 1:]))
    if not options:
        return None
    approve = refine = ""
    for digit, label in options:
        low = label.lower()
        if not approve and low.startswith(APPROVE_LABEL[0]) and APPROVE_LABEL[1] in low:
            approve = digit
        elif not refine and low.startswith(REFINE_LABEL):
            refine = digit
    return PlanReview(tuple(options), selected, approve, refine)


def approve_keys(prompt: PlanReview) -> List[Tuple[str, bool]]:
    """The keystrokes that accept the plan: its digit moves the cursor, Enter submits."""
    return [(prompt.approve_key, True)]


def refine_cursor_keys(prompt: PlanReview) -> List[Tuple[str, bool]]:
    """The first half of a refine: the digit that puts the cursor on "Suggest changes"."""
    return [(prompt.refine_key, False)]


def note_keys(note: str) -> List[Tuple[str, bool]]:
    """The second half: the note typed into the open field, then Enter."""
    return [(note, True)]


def clean_note(raw: object) -> str:
    """The note as one line of printable characters (a control character would reach
    the field as a key), ``""`` when nothing is left or it is over :data:`NOTE_MAX`."""
    joined = " ".join(str(raw or "").split())
    text = "".join(c for c in joined if c.isprintable()).strip()
    return text if len(text) <= NOTE_MAX else ""
