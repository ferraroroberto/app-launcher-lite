"""Where one Copilot conversation id lives on this PC: its session folder, the
folder it ran in, the Coding project that folder is, and the running Copilot
processes that hold it.

The ``#resume/<id>`` link another app opens carries only the conversation id.
Copilot names each conversation's folder after its id
(``~/.copilot/session-state/<id>/``) and records the folder it ran in as
``cwd`` in that folder's ``workspace.yaml``, so the id alone finds both with a
couple of ``stat`` calls and one small read: no scan.

Which live session runs the conversation is answered in the router from the
session-host's list. Where that cannot say (several sessions share a folder and
nothing names each one's conversation), the ``inuse.<pid>.lock`` files a
Copilot process keeps in every folder it opened still say a running process
holds the conversation: :func:`holder_starts` and :func:`pair_with_session`
read them, so a conversation already running is never started a second time.

Pure apart from the filesystem and process-table reads.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil

from src.registry import AppEntry
from src.session_view.conversation import copilot_reopen
from src.session_view.files.directory_names import canonical_dir
from src.session_view.reading import transcript_locate

_CONVERSATION_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# The session-host stamps ``started_at`` as it spawns the PTY and Copilot's own
# process starts inside that spawn (its session folder follows 3.7 s later,
# see transcript_locate), so 30 s pairs a launch with its own process and
# never with one started a minute apart.
_PAIR_SLOP_S = 30.0


@dataclass(frozen=True)
class Located:
    """A conversation's session folder, the folder it ran in (``""`` when its
    ``workspace.yaml`` names none), and the Coding project for that folder."""

    folder: Path
    cwd: str
    entry: Optional[AppEntry]


def normalize_id(raw: object) -> Optional[str]:
    """The lower-case conversation id ``raw`` spells, ``None`` when it is not one."""
    text = str(raw or "").strip().lower()
    return text if _CONVERSATION_ID_RE.match(text) else None


def owning_entry(cwd: str, entries: List[AppEntry], hint: str = "") -> Optional[AppEntry]:
    """The Coding project whose folder is ``cwd`` (junctions resolved), else
    the hinted project when the conversation names no folder at all."""
    rows = [e for e in entries if e.project_dir]
    if cwd:
        return next((e for e in rows if canonical_dir(e.project_dir) == cwd), None)
    return next((e for e in rows if e.id == hint), None) if hint else None


def locate(conversation_id: str, entries: List[AppEntry], hint: str = "") -> Optional[Located]:
    """Find ``conversation_id`` on this PC, ``None`` when Copilot has no
    conversation with that id here.

    ``hint`` is a Coding project id the link suggested. The folder lookup
    needs none, so it only names the project of a conversation whose
    ``workspace.yaml`` records no ``cwd``; an unknown one is ignored, never an
    error. Raises :class:`OSError` when the session-state folder exists but
    cannot be read: that is not the same answer as "no such conversation".
    """
    state_dir = transcript_locate._COPILOT_STATE_DIR
    folder = state_dir / conversation_id
    if not (folder / "events.jsonl").is_file():
        if state_dir.exists() and not state_dir.is_dir():
            raise OSError(f"{state_dir} is not a folder")
        return None
    cwd, _created = transcript_locate._copilot_workspace(folder / "workspace.yaml")
    return Located(folder=folder, cwd=cwd, entry=owning_entry(cwd, entries, hint))


def resumable(located: Located) -> bool:
    """Whether a launch can resume it: someone said something in it. A launch
    folder nobody typed in has nothing to come back to."""
    return not copilot_reopen.holds_no_turn(located.folder / "events.jsonl")


def holder_starts(folder: Path) -> Dict[int, float]:
    """``{pid: process start}`` for the running processes holding ``folder``
    open. A pid that has exited, or was reused by a process started after its
    lock was taken, holds nothing."""
    starts: Dict[int, float] = {}
    for pid, opened in copilot_reopen.lock_holders(folder, 0.0).items():
        try:
            created = psutil.Process(pid).create_time()
        except psutil.Error:
            continue
        if created <= opened + 1.0:
            starts[pid] = created
    return starts


def pair_with_session(started: float, sessions: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The one launcher session a holding process started ``started`` is.

    Paired only when exactly one session (already narrowed to the
    conversation's folder) started within :data:`_PAIR_SLOP_S` of it.
    Sessions launched together (a boot's autostart) pair with nothing, and the
    caller then reports the conversation as busy instead of guessing.
    """
    near = [
        s for s in sessions
        if (at := transcript_locate._started_epoch(s)) is not None and abs(at - started) <= _PAIR_SLOP_S
    ]
    return near[0] if len(near) == 1 else None
