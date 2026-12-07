"""The record of the Copilot conversation each Team OS skill was last launched into."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from src.team_os import last_session


@pytest.fixture(autouse=True)
def _store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "last-session.json"
    monkeypatch.setattr(last_session, "STORE_FILE", path)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))
    return path


def test_nothing_is_recorded_before_the_first_launch() -> None:
    assert last_session.read_all() == {}
    assert last_session.resolve("standup") == (last_session.NONE, "")


def test_a_record_is_read_back_and_the_newest_wins() -> None:
    first, second = last_session.new_session_id(), last_session.new_session_id()
    last_session.record("standup", first, now=1.0)
    last_session.record("standup", second, now=2.0)
    assert last_session.read_all() == {"standup": {"session_id": second, "at": 2.0}}


def test_a_corrupt_or_hand_edited_file_drops_what_is_not_a_uuid(_store: Path) -> None:
    good = str(uuid.uuid4())
    _store.write_text(
        '{"a": {"session_id": "../../x", "at": 1}, "b": {"session_id": "%s", "at": 2}, "c": 7}' % good,
        encoding="utf-8",
    )
    assert last_session.read_all() == {"b": {"session_id": good, "at": 2.0}}
    _store.write_text("{not json", encoding="utf-8")
    assert last_session.read_all() == {}


def test_only_the_newest_entries_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(last_session, "MAX_ENTRIES", 2)
    for index, skill in enumerate(("a", "b", "c")):
        last_session.record(skill, last_session.new_session_id(), now=float(index))
    assert set(last_session.read_all()) == {"b", "c"}


def test_the_log_decides_resumable_or_gone(tmp_path: Path) -> None:
    session_id = last_session.new_session_id()
    assert last_session.log_state(session_id) == last_session.GONE
    log = tmp_path / "copilot-home" / "session-state" / session_id / "events.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("", encoding="utf-8")
    assert last_session.log_state(session_id) == last_session.RESUMABLE


def test_a_log_that_cannot_be_read_is_unknown_not_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "stat", refuse)
    assert last_session.log_state(last_session.new_session_id()) == last_session.UNKNOWN
