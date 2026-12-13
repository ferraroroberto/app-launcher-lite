"""The context percent and AI credits each live Copilot session last showed, one
memory for every reader of them (the context route and the sessions poll).

A footer caught mid-repaint reads nothing for an instant, so a figure outlives
such a read by :data:`KEEP_S`. Past that the credits are unknown (``None``),
never an old number and never a zero. The context percent is kept for the
session, marked stale, until a compaction makes it describe a window that is
gone. A figure unread for :data:`KEEP_S` gets one log line naming the footer
rows on screen, so a Copilot release that moves or renames a figure can be
diagnosed from it. The line is written again only after the figure has been
read in between.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, NamedTuple, Optional, Tuple

from src.session_view.copilot_credits import ai_credits_used
from src.session_view.copilot_footer import footer
from src.session_view.copilot_session import context_percent

logger = logging.getLogger(__name__)

# A few reads of the overlay's 10 s poll or the sessions poll's 15 s cache.
KEEP_S = 60.0
# How much of each footer row the log line carries.
_LOGGED_ROW_CHARS = 160


class Figures(NamedTuple):
    """``None`` is unknown. ``percent_stale``: the percent is one the screen has
    not shown for :data:`KEEP_S`."""

    percent: Optional[int]
    ai_credits: Optional[float]
    percent_stale: bool = False


@dataclass
class _Memory:
    # (value, monotonic time it was read off the screen)
    percent: Optional[Tuple[int, float]] = None
    # Epoch seconds of that percent's read, comparable with the event log's.
    percent_read_at: float = 0.0
    credits: Optional[Tuple[float, float]] = None
    # The figures already reported as unrecognised.
    logged: FrozenSet[str] = field(default_factory=frozenset)


_sessions: Dict[str, _Memory] = {}


def _kept(reading: Optional[Tuple[float, float]], now: float):
    return reading[0] if reading is not None and now - reading[1] <= KEEP_S else None


def _log_unrecognised(sid: str, memory: _Memory, figures: Figures, lines: List[str]) -> None:
    unknown = frozenset(
        name for name, value in (("context", figures.percent), ("credits", figures.ai_credits))
        if value is None
    )
    if unknown - memory.logged:
        rows = footer(lines)
        seen = [" ".join(row.split())[:_LOGGED_ROW_CHARS] for row in rows.above + rows.below]
        logger.info(
            "ℹ️ copilot footer %s: no %s figure recognised; footer rows seen: %s",
            sid[:8], " or ".join(sorted(unknown)), seen,
        )
    memory.logged = unknown


def _figures(memory: _Memory, now: float) -> Figures:
    percent = memory.percent
    return Figures(
        None if percent is None else percent[0],
        _kept(memory.credits, now),
        percent is not None and now - percent[1] > KEEP_S,
    )


def observe(
    sid: str, lines: Optional[List[str]], compacted_at: Optional[float] = None
) -> Figures:
    """Take a reading of the session's screen (``None``: it could not be read)
    and answer what is known about it now. ``compacted_at`` is the session's
    last compaction (epoch seconds): a percent read before it is dropped."""
    now = time.monotonic()
    memory = _sessions.setdefault(sid, _Memory())
    if lines is not None:
        percent, credits = context_percent(lines), ai_credits_used(lines)
        if percent is not None:
            memory.percent = (percent, now)
            memory.percent_read_at = time.time()
        if credits is not None:
            memory.credits = (credits, now)
    if compacted_at is not None and memory.percent_read_at < compacted_at:
        memory.percent = None
    if lines is not None:
        recent = Figures(_kept(memory.percent, now), _kept(memory.credits, now))
        _log_unrecognised(sid, memory, recent, lines)
    return _figures(memory, now)


def recall(sid: str) -> Figures:
    """What is still known about the session, without a new reading."""
    return _figures(_sessions.get(sid) or _Memory(), time.monotonic())


def forget(sid: str) -> None:
    """Drop a session that is gone."""
    _sessions.pop(sid, None)


def reset() -> None:
    """Drop every session (tests)."""
    _sessions.clear()
