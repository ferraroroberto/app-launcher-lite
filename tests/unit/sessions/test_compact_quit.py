"""Compact and quit's sequencing against a fake session."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import List

import pytest

from app.webapp import compact_quit
from app.webapp.routers.sessions.session_compact_quit import _dialog_open


def _line(trigger: str = "manual", **data) -> bytes:
    event = {"type": "session.compaction_complete",
             "data": {"success": True, "outcome": "applied", "trigger": trigger, **data}}
    return (json.dumps(event) + "\n").encode()


_DONE = _line()
_AUTO = _line("threshold")
_CANCELLED = _line(success=False, outcome="cancelled", error="Compaction Cancelled")
_NOTHING = _line(success=False, outcome="not_applicable", error=None)


class _Session:
    """An event log and the calls the sequence makes on its session."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "events.jsonl"
        # An earlier compaction must not read as this one finishing.
        self.path.write_bytes(_DONE)
        self.calls: List[str] = []
        self.gone = False

    def write(self, data: bytes) -> None:
        with self.path.open("ab") as fh:
            fh.write(data)

    async def send(self) -> dict:
        self.calls.append("compact")
        return {"submit_state": "confirmed"}

    async def alive(self) -> bool:
        return not self.gone

    async def quit(self) -> None:
        self.calls.append("quit")

    async def start(self, sid: str, timeout_s: float = 5.0) -> "asyncio.Task[None]":
        return await compact_quit.start(
            sid, self.path, send_compact=self.send, alive=self.alive,
            quit_session=self.quit, timeout_s=timeout_s, poll_s=0.01)


def test_quits_only_after_the_finish_signal(tmp_path: Path) -> None:
    async def run() -> None:
        session = _Session(tmp_path)
        task = await session.start("ok")
        session.write(_AUTO + _DONE[:20])
        await asyncio.sleep(0.1)
        assert session.calls == ["compact"]
        assert compact_quit.status("ok")["state"] == compact_quit.COMPACTING
        session.write(_DONE[20:])
        await asyncio.wait_for(task, 5)
        assert session.calls == ["compact", "quit"]
        assert compact_quit.status("ok") is None

    asyncio.run(run())


@pytest.mark.parametrize("record, timeout_s, reason", [
    (_CANCELLED, 5.0, "Compaction Cancelled"),
    (_NOTHING, 5.0, "not_applicable"),
    (b"", 0.05, "no sign it finished"),
], ids=["cancelled", "nothing-to-compact", "timed-out"])
def test_a_failed_or_unfinished_compaction_leaves_the_session_running(
    tmp_path: Path, record: bytes, timeout_s: float, reason: str
) -> None:
    async def run() -> None:
        session = _Session(tmp_path)
        task = await session.start(reason, timeout_s)
        session.write(record)
        await asyncio.wait_for(task, 5)
        assert session.calls == ["compact"]
        entry = compact_quit.status(reason)
        assert entry["state"] == compact_quit.FAILED and reason in entry["reason"]
        assert not compact_quit.in_flight(reason)

    asyncio.run(run())


def test_a_session_stopped_meanwhile_is_dropped_quietly(tmp_path: Path) -> None:
    async def run() -> None:
        session = _Session(tmp_path)
        task = await session.start("gone")
        session.gone = True
        await asyncio.wait_for(task, 5)
        assert session.calls == ["compact"]
        assert compact_quit.status("gone") is None

    asyncio.run(run())


def test_a_waiting_question_is_seen_before_anything_is_typed(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    log.write_text(json.dumps({"type": "tool.execution_start", "data": {
        "toolName": "ask_user", "toolCallId": "c1", "arguments": {}}}) + "\n", encoding="utf-8")
    assert _dialog_open(log)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "tool.execution_complete", "data": {"toolCallId": "c1"}}) + "\n")
    assert not _dialog_open(log)
