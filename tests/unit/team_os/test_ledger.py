"""The launch ledger: when each Team OS skill was last launched from this app."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.team_os import ledger


@pytest.fixture(autouse=True)
def _store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "ledger.json"
    monkeypatch.setattr(ledger, "STORE_FILE", path)
    return path


def test_nothing_is_launched_before_the_first_record() -> None:
    assert ledger.read_last_launched() == {}


def test_a_launch_is_read_back_and_the_newest_wins() -> None:
    ledger.record_launch("standup", now=100.0)
    ledger.record_launch("plan", now=150.0)
    ledger.record_launch("standup", now=200.0)
    assert ledger.read_last_launched() == {"standup": 200.0, "plan": 150.0}


def test_a_corrupt_file_reads_as_nothing_launched_and_is_replaced(_store: Path) -> None:
    _store.write_text("{not json", encoding="utf-8")
    assert ledger.read_last_launched() == {}
    ledger.record_launch("standup", now=5.0)
    assert ledger.read_last_launched() == {"standup": 5.0}


def test_a_value_that_is_not_a_time_is_dropped(_store: Path) -> None:
    _store.write_text('{"a": "yesterday", "b": true, "c": 7}', encoding="utf-8")
    assert ledger.read_last_launched() == {"c": 7.0}


def test_only_the_newest_entries_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger, "MAX_ENTRIES", 2)
    for index, skill in enumerate(("a", "b", "c")):
        ledger.record_launch(skill, now=float(index))
    assert ledger.read_last_launched() == {"b": 1.0, "c": 2.0}
