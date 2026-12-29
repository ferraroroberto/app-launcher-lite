"""Whole lines of an append-only event log, read by byte window.

The readers under :mod:`src.session_view.reading.transcript`: backwards from a
window edge, forwards from a known line boundary, and the pass that leaves a
sub-agent's lines out. Every line comes back as ``(byte offset, text)``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, FrozenSet, List, Optional, Tuple

from src.transcript_flavors._shared import Line, _loads
from src.transcript_flavors.copilot import event_owner


def read_lines_before(path: Path, start: int, end: int) -> Tuple[List[Line], Optional[int]]:
    """Complete lines of ``path`` that begin in ``[start, end)``.

    Returns ``(lines, oldest_offset)`` — each line as ``(byte offset,
    decoded text)`` in file order, and the offset of the oldest line kept
    (``None`` when the window held no complete line). A line torn at
    ``start`` is dropped — its start lies before the window, so the *next*
    (older) window contains it whole — unless ``start`` is 0 or the byte
    before it is a newline, in which case nothing is torn. Raises OSError on
    a read failure; callers turn that into a distinct "read failed".
    """
    if end <= start:
        return [], None
    read_from = start - 1 if start > 0 else 0
    with path.open("rb") as fh:
        fh.seek(read_from)
        raw = fh.read(end - read_from)
    if start > 0:
        # raw[0] is the byte *before* the window: a newline means the window
        # starts on a line boundary; anything else means a torn first line.
        if raw[:1] == b"\n":
            raw = raw[1:]
            pos = start
        else:
            cut = raw.find(b"\n")
            if cut < 0:
                return [], None
            raw = raw[cut + 1:]
            pos = start + cut  # the dropped prefix spanned [start-1, start+cut)
    else:
        pos = 0
    lines: List[Line] = []
    oldest: Optional[int] = None
    for chunk in raw.split(b"\n"):
        offset = pos
        pos += len(chunk) + 1
        if not chunk.strip():
            continue
        if oldest is None:
            oldest = offset
        lines.append((offset, chunk.decode("utf-8", errors="replace")))
    return lines, oldest


LineKey = Callable[[str], Optional[str]]


def drop_partial_leading_message(lines: List[Line], line_key: LineKey) -> List[Line]:
    """Drop every message whose span reaches the window's leading edge.

    A window edge can fall inside a multi-line message: Claude writes one
    line per content block under one ``message.id``, and a message's span
    runs from its first to its last line *with tool results (and a
    sub-agent's own messages) in between* — measured on a real transcript,
    1 in 13 messages carries a tool result between its ``tool_use`` and its
    trailing text. The lines before the edge are unread, so a keyed line at
    the edge may be a message's tail: drop through that message's last line,
    and repeat while the new leading line is keyed (a nested sub-agent
    message inside a parent's span). Dropping a message that was in fact
    whole costs nothing — the next, older window re-reads those lines,
    since it ends where the kept lines begin — and guarantees a page never
    opens with half a message.
    """
    keys = [line_key(raw) for _, raw in lines]
    i = 0
    while i < len(lines) and keys[i] is not None:
        key = keys[i]
        last = max(j for j in range(i, len(lines)) if keys[j] == key)
        i = last + 1
    return lines[i:]


def without(lines: List[Line], skip: FrozenSet[str]) -> List[Line]:
    """``lines`` less those a sub-agent named in ``skip`` wrote. Only a line
    carrying an owner field is parsed; no entry is built for a dropped one."""
    if not skip:
        return lines
    kept: List[Line] = []
    for line in lines:
        raw = line[1]
        if '"agentId"' in raw or '"parentToolCallId"' in raw:
            obj = _loads(raw)
            if obj is not None and event_owner(obj) in skip:
                continue
        kept.append(line)
    return kept


def read_lines_from(path: Path, start: int, span: int, eof: int) -> Tuple[List[Line], int]:
    """Complete lines of ``path`` starting exactly at ``start`` — a known
    line boundary, unlike :func:`read_lines_before`'s arbitrary window edge
    — for up to ``span`` bytes.

    Returns ``(lines, end)``: ``end`` is the byte position just past the
    last complete line kept. A line torn at the window's far edge is
    dropped (``end`` stops before it) unless the window reached ``eof``, in
    which case the file has nothing more to complete it with, so it counts
    as whole. ``(``[]``, start)`` means nothing complete fit — the caller
    widens ``span`` and reads the same ``start`` again.
    """
    with path.open("rb") as fh:
        fh.seek(start)
        raw = fh.read(span)
    end = start + len(raw)
    if end < eof:
        cut = raw.rfind(b"\n")
        if cut < 0:
            return [], start
        raw = raw[:cut]
        end = start + cut + 1
    lines: List[Line] = []
    pos = start
    for chunk in raw.split(b"\n"):
        offset = pos
        pos += len(chunk) + 1
        if chunk.strip():
            lines.append((offset, chunk.decode("utf-8", errors="replace")))
    return lines, end
