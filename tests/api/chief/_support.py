"""Shared builders for the fleet-chief tests: state rows, transcripts and the remembered pointer."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.chief import pointer as chief_pointer

# An existing folder that holds no chief helpers: the endpoint tests need the chief's
# working folder to exist, and nothing there lets the mark or claim code run a script.
CHIEF_DIR = str(Path(__file__).resolve().parent)


def _chief_row(**extra):
    row = {
        "session_id": "chief-old",
        "kind": "pty",
        "agent": "claude",
        "label": "chief",
        "name": "chief",
        "alive": True,
    }
    row.update(extra)
    return row


def _chief_state_row(session_id, updated_at, **extra):
    row = {
        "launcher_session_id": session_id, "agent": "claude",
        "name": "chief", "cwd": CHIEF_DIR,
        "updated_at": updated_at,
    }
    row.update(extra)
    return row


def _transcript(tmp_path: Path, conversation: str, *, typed: bool) -> str:
    """A Copilot chief conversation's log, with or without a typed human prompt.

    The bootstrap lines are what a launcher-spawned, never-talked-to chief
    writes: the ``/chief`` command, then autopilot's own empty continuation,
    neither typed by a person. The folder's name is the conversation id.
    """
    lines = [
        {"type": "session.start", "data": {"sessionId": conversation}},
        {"type": "user.message", "data": {"content": "/chief"}},
        {"type": "assistant.message", "data": {"content": "read the handover"}},
        {"type": "user.message", "data": {"content": "", "source": "autopilot"}},
    ]
    if typed:
        lines.append({"type": "user.message", "data": {"content": "how is it going?"}})
    return _log(tmp_path, conversation, "\n".join(json.dumps(line) for line in lines) + "\n")


def _log(tmp_path: Path, conversation: str, text: str = "") -> str:
    """The conversation's ``events.jsonl`` in the redirected session-state
    folder; an empty one is there but says nothing about its substance."""
    target = tmp_path / "session-state" / conversation / "events.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return str(target)


def _recent_iso(**delta_kwargs) -> str:
    """An ISO-8601 UTC stamp ``delta_kwargs`` in the past from the *real*
    current time (issue #658) — for rows exercised through the HTTP-level
    ``/api/board/chief/ensure`` endpoint, which calls ``board.utc_now()``
    internally with no way to inject a frozen clock. A hardcoded calendar
    date here goes permanently stale the moment real wall-clock time
    crosses ``board.STATE_STALE_AFTER`` (24h) past it — this stays valid
    on any run date. Tests that already control ``now=`` directly (see
    ``test_stale_row_past_24h_is_excluded``) don't need this."""
    stamp = datetime.now(timezone.utc) - timedelta(**delta_kwargs)
    return stamp.isoformat().replace("+00:00", "Z")


def _chief(*, transcript=None, hours=0, minutes=0, **extra):
    """One state-row spec for the ranker table: how old, and what its
    log holds (``typed`` / ``blank`` / ``empty``), ``nowhere`` for an id no
    conversation on disk has, or none for a log the row does not record."""
    return {"age": {"hours": hours, "minutes": minutes}, "transcript": transcript, **extra}


def _write_pointer(session_id, transcript_path, *, age=None, source="live"):
    """Put a pointer on disk with an explicit ``seen_at`` age.

    Writes raw rather than going through ``write_chief_pointer`` because these
    tests care about a pointer that was stamped days ago — the writer always
    stamps *now*. The path comes from the module global the autouse
    ``_isolated_chief_pointer`` fixture has already redirected at ``tmp_path``.
    """
    seen = datetime.now(timezone.utc) - (age or timedelta(minutes=1))
    chief_pointer.CHIEF_POINTER_FILE.write_text(
        json.dumps({
            "session_id": session_id,
            "transcript_path": str(transcript_path),
            "seen_at": seen.isoformat().replace("+00:00", "Z"),
            "source": source,
        }),
        encoding="utf-8",
    )
