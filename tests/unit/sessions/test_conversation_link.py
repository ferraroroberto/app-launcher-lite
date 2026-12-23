"""Finding one Copilot conversation by id (the ``#resume/<id>`` link) and
pairing a process that holds it with its launcher session."""

from __future__ import annotations

import os
import time
from pathlib import Path

import psutil
import pytest

from src.registry import AppEntry
from src.scanner import KIND_CLAUDE_CODE
from src.session_view.conversation import conversation_link
from src.session_view.reading import transcript_locate
from tests.api.sessions.test_resolve_conversation import write_conversation

CID = "11111111-2222-3333-4444-555555555555"


def _entry(app_id: str, project_dir: Path) -> AppEntry:
    return AppEntry(id=app_id, name=app_id, kind=KIND_CLAUDE_CODE, project_dir=str(project_dir))


@pytest.fixture
def store(tmp_path, monkeypatch):
    root = tmp_path / "session-state"
    root.mkdir()
    monkeypatch.setattr(transcript_locate, "_COPILOT_STATE_DIR", root)
    return root


def test_normalize_id_lowercases_and_refuses_what_is_not_an_id():
    assert conversation_link.normalize_id(f"  {CID.upper()} ") == CID
    assert conversation_link.normalize_id("../etc") is None
    assert conversation_link.normalize_id(None) is None


def test_locate_finds_the_project_the_conversation_ran_in(store, tmp_path):
    repo, other = tmp_path / "repo", tmp_path / "other"
    repo.mkdir()
    write_conversation(store, CID, repo)
    found = conversation_link.locate(CID, [_entry("other", other), _entry("repo", repo)])
    assert found.entry.id == "repo" and found.folder == store / CID
    assert conversation_link.resumable(found)


def test_a_folder_that_is_no_coding_project_has_no_entry(store, tmp_path):
    write_conversation(store, CID, tmp_path / "elsewhere")
    found = conversation_link.locate(CID, [_entry("repo", tmp_path / "repo")], hint="repo")
    assert found is not None and found.entry is None


def test_the_hint_names_the_project_only_when_no_folder_is_recorded(store, tmp_path):
    (store / CID).mkdir()
    (store / CID / "events.jsonl").write_text("", encoding="utf-8")
    found = conversation_link.locate(CID, [_entry("repo", tmp_path / "repo")], hint="repo")
    assert found.cwd == "" and found.entry.id == "repo"
    assert not conversation_link.resumable(found)


def test_an_unknown_id_or_hint_answers_none_never_an_error(store):
    assert conversation_link.locate(CID, [], hint="nope") is None


def test_no_state_folder_is_no_conversation_but_a_file_there_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(transcript_locate, "_COPILOT_STATE_DIR", tmp_path / "missing")
    assert conversation_link.locate(CID, []) is None
    not_a_folder = tmp_path / "file"
    not_a_folder.write_text("", encoding="utf-8")
    monkeypatch.setattr(transcript_locate, "_COPILOT_STATE_DIR", not_a_folder)
    with pytest.raises(OSError):
        conversation_link.locate(CID, [])


def test_holder_starts_names_a_running_process_and_skips_a_dead_or_reused_pid(tmp_path):
    folder = tmp_path / CID
    folder.mkdir()
    me = os.getpid()
    (folder / f"inuse.{me}.lock").write_text("", encoding="utf-8")
    assert conversation_link.holder_starts(folder) == {me: psutil.Process(me).create_time()}
    # A lock older than the process that now has its pid was a finished one's.
    old = psutil.Process(me).create_time() - 3600
    os.utime(folder / f"inuse.{me}.lock", (old, old))
    assert conversation_link.holder_starts(folder) == {}


def test_a_process_pairs_with_the_one_session_started_with_it():
    now = time.time()
    mine, older = {"session_id": "mine", "started_at": now}, {"session_id": "older", "started_at": now - 3600}
    assert conversation_link.pair_with_session(now + 3, [mine, older]) is mine
    twin = {"session_id": "twin", "started_at": now + 1}
    assert conversation_link.pair_with_session(now + 3, [mine, twin]) is None
