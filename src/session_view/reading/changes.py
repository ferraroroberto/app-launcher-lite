"""Changed files of one agent session, folded from its transcript.

The session's ⋮ → *Changed files* lists every file its edit steps created,
modified or (best effort) deleted, with +/- counts, and opens each file into
the diffs of its own edits, in order. Deliberately built from the transcript
alone, never ``git diff``: the working tree mixes this session's edits with
other work in the same folder, and shows nothing once the work is committed
or the worktree is gone — the transcript is the durable record that still
holds after both.

Copilot records only the call and its result, so the fold runs the
flavour's own entry builder — the one Chat uses — and reads the ``edited`` /
``wrote`` / ``deleted`` steps it built, skipping any marked ``error``. The
per-file totals are the sum of the per-step counts a Chat step shows, by
construction. Those diffs are worked out from the edit's own text, so most
carry no line numbers (:mod:`._shared`).

Bounded work per request: the fold reads at most :data:`FLAVOR_SCAN_CEILING`
bytes, in windows of :data:`FLAVOR_WINDOW` so memory stays flat. It reads the
*newest* part of the file and reports ``partial`` with a ``next_cursor`` when
it cuts; passing it back as ``before`` reads the next older window, so a long
transcript is paged back to its start. The per-file reads (a diff, the jail)
take ``since``, the oldest cursor the panel has loaded, so a file found in an
older window opens too.

The panel's File view is the one place this module touches a changed
file itself: :func:`changed_file_path` finds a requested file in the fold
(the jail), :func:`read_text_file` reads it, bounded, with a distinct refusal
per reason it can't be shown.
"""

from __future__ import annotations

import posixpath
from pathlib import Path, PureWindowsPath
from typing import (
    Any,
    Dict,
    FrozenSet,
    Iterator,
    List,
    NamedTuple,
    Optional,
    Set,
    Tuple,
)

from src.session_view.reading.shell_changes import file_ops
from src.session_view.reading.transcript import FLAVORS
from src.transcript_flavors._shared import DIFF_FULL_BYTES, Hunk, cap_diff

FLAVOR_SCAN_CEILING = 64 * 1024 * 1024
FLAVOR_WINDOW = 16 * 1024 * 1024
_EDIT_VERBS = frozenset({"edited", "wrote", "deleted", "ran"})

STATUS_ADDED = "A"
STATUS_MODIFIED = "M"
STATUS_DELETED = "D"
STATUS_RENAMED = "R"


class Edit(NamedTuple):
    """One successful edit step, whichever agent made it."""
    path: str
    hunks: List[Hunk]
    created: bool
    ts: Any
    deleted: bool = False
    added: int = 0
    removed: int = 0
    truncated: bool = False    # the recorded diff was already cut at DIFF_FULL_BYTES
    renamed_from: Optional[str] = None   # a shell move: the path it came from
    via: Optional[str] = None            # the shell command that did it ("rm", "git mv", ...)
    unsure: bool = False                 # a command that may have removed files it did not name


def _key(path: str) -> str:
    """Fold key for one file: Windows paths compare case-insensitively and
    either slash."""
    return path.replace("\\", "/").rstrip("/").lower()


def _line_start(path: Path, start: int) -> int:
    """The first line boundary at or after byte ``start``: ``start`` itself
    when it sits on one (the byte before is a newline), else the start of
    the next line, so a window that lands mid-line drops only that torn
    line's head — it belongs to the older window ending here."""
    if start <= 0:
        return 0
    with path.open("rb") as fh:
        fh.seek(start - 1)
        return start - 1 + len(fh.readline())


def _span(path: Path, ceiling: int, before: Optional[int], since: Optional[int]) -> Tuple[int, int]:
    """``(first, end)``: the bytes one request reads. ``end`` is ``before``
    (the ``next_cursor`` of the window after it) or the file's end; the start
    is ``since`` when the caller names it (every window the panel has loaded),
    else ``ceiling`` bytes back. ``first`` is the first whole line there, and
    — unless that line is past ``end`` — the cursor of the next older window."""
    size = path.stat().st_size
    end = size if before is None else max(0, min(before, size))
    start = max(0, min(since, end)) if since is not None else max(0, end - ceiling)
    first = _line_start(path, start)
    return (first if first < end else start), end


def _windows(path: Path, first: int, end: int) -> Iterator[List[Tuple[int, str]]]:
    """The complete lines of ``path`` from the line boundary ``first`` up to
    byte ``end``, as ``(byte offset, text)`` in groups of about
    :data:`FLAVOR_WINDOW` bytes."""
    with path.open("rb") as fh:
        fh.seek(first)
        pos = first
        chunk: List[Tuple[int, str]] = []
        used = 0
        for raw in fh:
            if pos >= end:
                break
            offset, pos = pos, pos + len(raw)
            if not raw.strip():
                continue
            chunk.append((offset, raw.decode("utf-8", errors="replace")))
            used += len(raw)
            if used >= FLAVOR_WINDOW:
                yield chunk
                chunk, used = [], 0
        if chunk:
            yield chunk


def _flavor_edits(path: Path, flavor: str, before: Optional[int] = None,
                  since: Optional[int] = None, project: Optional[str] = None,
                  only: Optional[FrozenSet[str]] = None) -> Tuple[Iterator[Edit], int]:
    """``(edits, offset)`` from the flavour's own entry builder, in file
    order, bounded by :data:`FLAVOR_SCAN_CEILING`. A call's outcome can sit in the
    next window, so a successful-looking edit with no result yet is held back
    and its lines are read again with that window — never split from its
    result. A call whose result lies past ``before`` has none here and counts
    as made, like a call the transcript ends on. ``only`` keeps one
    sub-agent's edits, by the keys its events carry."""
    build = FLAVORS[flavor][0]
    first, end = _span(path, FLAVOR_SCAN_CEILING, before, since)

    def walk() -> Iterator[Edit]:
        carried: List[Tuple[int, str]] = []
        seen: Set[Tuple[int, int]] = set()
        windows = _windows(path, first, end)
        window = next(windows, None)
        while window is not None:
            following = next(windows, None)
            final = following is None
            lines = carried + window
            entries = build(lines, only=only)
            per_line: Dict[int, int] = {}
            waiting: Optional[int] = None
            for e in entries:
                if e.get("kind") != "tool_call" or not isinstance(e.get("offset"), int):
                    continue
                offset = e["offset"]
                n = per_line.get(offset, 0)
                per_line[offset] = n + 1
                action = e.get("action")
                if not isinstance(action, dict) or action.get("verb") not in _EDIT_VERBS or (offset, n) in seen:
                    continue
                if e.get("result") is None and not final and lines[-1][0] - offset <= FLAVOR_WINDOW * 2:
                    waiting = offset if waiting is None else min(waiting, offset)
                    continue
                seen.add((offset, n))
                if e.get("error"):
                    continue
                yield from _steps_of(action, e.get("timestamp"), project)
            carried = [line for line in lines if waiting is not None and line[0] >= waiting]
            window = following

    return walk(), first


def _shell_edits(command: Any, ts: Any, project: Optional[str]) -> List[Edit]:
    """The removals and moves one shell command makes, as edits; a command
    that may also have touched files it did not name adds one ``unsure`` edit
    (no path) so the list can say so."""
    if not isinstance(command, str):
        return []
    ops, unsure = file_ops(command, project, lambda p: Path(p).is_dir())
    out = [
        Edit(op.src, [], False, ts, deleted=True, via=op.via) if op.dest is None
        else Edit(op.dest, [], False, ts, renamed_from=op.src, via=op.via)
        for op in ops
    ]
    if unsure:
        out.append(Edit("", [], False, ts, unsure=True))
    return out


def _steps_of(action: Dict[str, Any], ts: Any, project: Optional[str]) -> Iterator[Edit]:
    """The edits a built step stands for: its own, or a shell command's moves."""
    if action.get("verb") == "ran":
        yield from _shell_edits(action.get("command"), ts, project)
        return
    edit = _edit_of(action, ts)
    if edit is not None:
        yield edit


def _edit_of(action: Dict[str, Any], ts: Any) -> Optional[Edit]:
    """The :class:`Edit` a built step stands for, or None for a step that
    changed no line (an edit with no diff)."""
    path = action.get("path")
    if not isinstance(path, str) or not path:
        return None
    if action.get("verb") == "deleted":
        return Edit(path, [], False, ts, deleted=True)
    diff = action.get("diff")
    if not isinstance(diff, dict) or not diff.get("hunks"):
        return None
    return Edit(
        path, diff["hunks"], bool(action.get("created")), ts,
        added=int(action.get("added") or 0), removed=int(action.get("removed") or 0),
        truncated=bool(diff.get("truncated")),
    )


def _absolute(path: str) -> bool:
    return PureWindowsPath(path).is_absolute() or path.startswith(("/", "\\"))


def _resolved(path: str, project: Optional[str], flavor: str) -> str:
    """The path an edit names, made absolute against the project folder when
    the agent recorded it relative (a patch names files from its working
    folder)."""
    if not project or not path or _absolute(path):
        return path
    return posixpath.normpath(project.replace("\\", "/").rstrip("/") + "/" + path.replace("\\", "/"))


def _edits(path: Path, flavor: str, project: Optional[str],
           before: Optional[int] = None, since: Optional[int] = None,
           only: Optional[FrozenSet[str]] = None) -> Tuple[Iterator[Edit], int]:
    edits, offset = _flavor_edits(path, flavor, before, since, project, only)
    return (e._replace(path=_resolved(e.path, project, flavor)) for e in edits), offset


def _display(path: str, project: Optional[str]) -> str:
    """``path`` relative to the project folder when it sits under it, else
    the full path — forward slashes either way."""
    shown = path.replace("\\", "/")
    if project:
        root = project.replace("\\", "/").rstrip("/")
        if shown.lower().startswith(root.lower() + "/"):
            return shown[len(root) + 1:]
    return shown


def changed_files(path: Path, project_dir: Optional[str], flavor: str = "copilot",
                  before: Optional[int] = None, only: Optional[FrozenSet[str]] = None) -> Dict[str, Any]:
    """Every file the session's edits touched, folded per file.

    One call reads one window of the transcript: the newest, or the one that
    ends at ``before`` (the ``next_cursor`` of the window after it). The
    answer's ``next_cursor`` is the byte offset the window starts at, to pass
    back as ``before`` for the next older one, and None once the start of the
    transcript is read. A file edited in several windows is a row in each,
    with that window's counts; the caller merges them.

    ``files`` rows are ``{path, key, status, additions, deletions, steps}``:
    ``path`` is what the panel shows, ``key`` the recorded path the diff
    route takes back. ``status`` is ``A`` when the session's first touch
    created the file, ``M`` otherwise, and ``D`` when a step deleted it or —
    best effort — when the file is gone from disk while the project folder is
    still there (with the folder gone, a missing file says nothing, so
    nothing is marked). A later edit of a deleted file makes it ``M`` again.

    A file a shell command removed (``rm``, ``git rm``) or moved (``mv``,
    ``git mv``) is a row too — ``D``, or ``R`` with ``old_path`` — carrying
    ``via``, the command. ``unsure`` says a command also did something the
    fold could not name (a glob, a variable, ``xargs``), so the list may be
    short: the repo diff reads the disk instead. ``only`` (a sub-agent's
    keys) keeps that sub-agent's edits.
    """
    edits, offset = _edits(path, flavor, project_dir, before=before, only=only)
    files: Dict[str, Dict[str, Any]] = {}
    unsure = False
    for edit in edits:
        if edit.unsure:
            unsure = True
            continue
        row = files.get(_key(edit.path))
        if row is None:
            row = files[_key(edit.path)] = {
                "path": _display(edit.path, project_dir), "key": edit.path,
                "status": STATUS_ADDED if edit.created else STATUS_MODIFIED,
                "additions": 0, "deletions": 0, "steps": 0,
            }
        if edit.deleted:
            row["status"] = STATUS_DELETED
        elif edit.renamed_from:
            if row["steps"] == 0 or row["status"] == STATUS_DELETED:
                row["status"] = STATUS_RENAMED
            row["old_path"] = _display(edit.renamed_from, project_dir)
        elif row["status"] == STATUS_DELETED:
            row["status"] = STATUS_MODIFIED
        if edit.via:
            row["via"] = edit.via
        elif row["status"] != STATUS_DELETED:
            row.pop("via", None)
        row["additions"] += edit.added
        row["deletions"] += edit.removed
        row["steps"] += 1
    project_exists = bool(project_dir) and Path(str(project_dir)).is_dir()
    if project_exists:
        for row in files.values():
            if not Path(row["key"]).exists():
                row["status"] = STATUS_DELETED
    rows = sorted(files.values(), key=lambda r: r["path"].lower())
    return {
        "files": rows,
        "counts": {
            "additions": sum(r["additions"] for r in rows),
            "deletions": sum(r["deletions"] for r in rows),
        },
        "partial": offset > 0,
        "next_cursor": offset or None,
        "project_exists": project_exists,
        "unsure": unsure,
    }


def file_steps(path: Path, key: str, max_bytes: int = DIFF_FULL_BYTES,
               flavor: str = "copilot", project_dir: Optional[str] = None,
               since: Optional[int] = None, only: Optional[FrozenSet[str]] = None) -> Optional[Dict[str, Any]]:
    """The diffs of every edit the session made to ``key``, in order, all
    together capped at ``max_bytes``; None when the session never edited
    that file (so only a path the list handed out is ever answered).
    ``since`` is the oldest ``next_cursor`` the panel has loaded: the read
    covers everything the list does, not just the newest window."""
    edits, offset = _edits(path, flavor, project_dir, since=since, only=only)
    target = _key(key)
    steps: List[Dict[str, Any]] = []
    budget = max_bytes
    truncated = False
    found = False
    for edit in edits:
        if _key(edit.path) != target:
            continue
        found = True
        if truncated:
            continue
        diff = cap_diff(edit.hunks, budget)
        used = sum(len(line.encode("utf-8", errors="replace")) + 1 for h in diff["hunks"] for line in h["lines"])
        budget -= used
        step: Dict[str, Any] = {"timestamp": edit.ts, "created": edit.created, "diff": diff}
        if edit.deleted:
            step["deleted"] = True
        if edit.renamed_from:
            step["renamed_from"] = _display(edit.renamed_from, project_dir)
        if edit.via:
            step["via"] = edit.via
        steps.append(step)
        if diff["truncated"] or edit.truncated or budget <= 0:
            truncated = True
    if not found:
        return None
    return {"steps": steps, "truncated": truncated, "partial": offset > 0}


# ------------------------------------------------------------- the file itself
#
# The panel's File view and Open on PC act on the file as it is now on
# disk, so they read the file system — but only at a path the session's own
# edits name. That set is the jail: a request path is looked up in the fold,
# never joined to anything and opened, so `..`, another absolute path or a
# file the session only read is ``file_not_found`` before any disk access.

VIEW_MAX_BYTES = 256 * 1024

FILE_NOT_FOUND = "file_not_found"
FILE_DELETED = "deleted"
FILE_TOO_LARGE = "too_large"
FILE_NOT_TEXT = "not_text"


class FileRefusal(Exception):
    """Why a changed file can't be shown, as its own ``reason``; ``size`` is
    the file's size on disk for ``too_large``."""

    def __init__(self, reason: str, size: Optional[int] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.size = size


def changed_file_path(path: Path, requested: str, flavor: str = "copilot",
                      project_dir: Optional[str] = None, since: Optional[int] = None) -> Optional[str]:
    """The absolute path of the file ``requested`` names, when this session's
    edits touched it; None otherwise.

    ``requested`` is a ``key`` the list handed out, or a path a Chat step
    recorded: relative paths resolve against the project folder exactly as the
    fold resolves them (:func:`_resolved`), so both match the same row. A
    recorded path that is still relative (no project folder to resolve it
    against) names no file on disk, so it is None too.
    """
    target = _key(_resolved(requested, project_dir, flavor))
    edits, _offset = _edits(path, flavor, project_dir, since=since)
    # The first spelling, as the list's ``key`` keeps it: a later step may
    # record the same file in another case or with other slashes.
    found = next((edit.path for edit in edits if _key(edit.path) == target), None)
    if found is None or not _absolute(found):
        return None
    return found


def read_text_file(target: str, max_bytes: int = VIEW_MAX_BYTES) -> str:
    """The text of ``target``, at most ``max_bytes``, else :class:`FileRefusal`.

    ``deleted`` when nothing is there, ``too_large`` past the cap (read never
    starts), ``not_text`` for a NUL byte or bytes that aren't UTF-8 (a BOM is
    dropped). Any other ``OSError`` propagates: the route's ``read_failed``.
    """
    file = Path(target)
    try:
        size = file.stat().st_size
    except (FileNotFoundError, NotADirectoryError):
        raise FileRefusal(FILE_DELETED) from None
    if not file.is_file():
        raise FileRefusal(FILE_NOT_TEXT)
    if size > max_bytes:
        raise FileRefusal(FILE_TOO_LARGE, size)
    with file.open("rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:   # it grew between the stat and the read
        raise FileRefusal(FILE_TOO_LARGE, len(data))
    if b"\x00" in data:
        raise FileRefusal(FILE_NOT_TEXT)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FileRefusal(FILE_NOT_TEXT) from None
