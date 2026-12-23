"""Which user turns are automatic: the injection ledger, the doorbell line, hook holds, compact summaries."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest

from src import audit, board
from src.board.cards.exchange import copilot_last_exchange
from src.session_view.reading import automatic_turns as at
from src.session_view.reading import transcript as st
from tests.unit.transcript._support import (
    _assistant,
    _event,
    _live,
    _user,
    _write_jsonl,
)

SID = "chief-sid"
#: 2026-11-03T12:00:00Z
T0 = 1_793_707_200.0


def _entry(text: str, when: float, **extra: Any) -> Dict[str, Any]:
    from datetime import datetime, timezone

    stamp = datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"kind": "user", "text": text, "timestamp": stamp, **extra}


# ------------------------------------------------------------ the ledger


class TestLedger:
    def test_a_recorded_row_reads_back_oldest_first(self, tmp_path: Path):
        assert at.record_injected(SID, "later", "doorbell", directory=tmp_path, now=T0 + 5)
        assert at.record_injected(SID, "earlier", "doorbell", directory=tmp_path, now=T0)
        rows = at.read_ledger(SID, tmp_path)
        assert [r[0] for r in rows] == [T0, T0 + 5]
        assert rows[0][2] == "doorbell"

    def test_a_session_with_no_file_has_an_empty_ledger(self, tmp_path: Path):
        assert at.read_ledger(SID, tmp_path) == []

    def test_an_unreadable_ledger_is_unknown_not_empty(self, tmp_path: Path):
        path = at.ledger_path(SID, tmp_path)
        path.write_bytes(b"\xff\xfe not utf-8 \xff")
        assert at.read_ledger(SID, tmp_path) is None

    def test_a_torn_line_is_skipped_and_the_rest_still_read(self, tmp_path: Path):
        at.record_injected(SID, "a", "doorbell", directory=tmp_path, now=T0)
        with at.ledger_path(SID, tmp_path).open("a", encoding="utf-8") as fh:
            fh.write('{"ts": 1, "sha25\n')
        at.record_injected(SID, "b", "doorbell", directory=tmp_path, now=T0 + 1)
        assert len(at.read_ledger(SID, tmp_path)) == 2

    @pytest.mark.parametrize("bad", ["", "../escape", "a/b", "a\\b", "x.y"])
    def test_an_id_that_is_not_a_plain_token_never_names_a_path(self, tmp_path: Path, bad: str):
        assert at.ledger_path(bad, tmp_path) is None
        assert at.record_injected(bad, "a", "doorbell", directory=tmp_path) is False
        assert at.read_ledger(bad, tmp_path) is None
        assert list(tmp_path.iterdir()) == []

    def test_a_write_that_fails_reports_false_and_raises_nothing(self, tmp_path: Path):
        blocker = tmp_path / "not-a-dir"
        blocker.write_text("x", encoding="utf-8")
        assert at.record_injected(SID, "a", "doorbell", directory=blocker) is False


# ----------------------------------------------------- mark_automatic


class TestMarkAutomatic:
    def test_the_fixed_doorbell_line_is_automatic_without_any_ledger(self, tmp_path: Path):
        entries = [_entry(at.DOORBELL_LINE, T0)]
        assert at.mark_automatic(SID, entries, directory=tmp_path) == 1
        assert entries[0]["auto"] == "doorbell"

    def test_a_ledger_row_marks_the_matching_turn(self, tmp_path: Path):
        at.record_injected(SID, "tick the lane", "lane-steer", directory=tmp_path, now=T0)
        entries = [_entry("tick the lane", T0 + 2)]
        at.mark_automatic(SID, entries, directory=tmp_path)
        assert entries[0]["auto"] == "lane-steer"

    def test_the_same_text_with_no_ledger_row_stays_visible(self, tmp_path: Path):
        entries = [_entry("tick the lane", T0)]
        assert at.mark_automatic(SID, entries, directory=tmp_path) == 0
        assert "auto" not in entries[0]

    def test_one_row_is_spent_by_one_turn(self, tmp_path: Path):
        at.record_injected(SID, "again", "lane-steer", directory=tmp_path, now=T0)
        entries = [_entry("again", T0 + 1), _entry("again", T0 + 2)]
        at.mark_automatic(SID, entries, directory=tmp_path)
        assert ["auto" in e for e in entries] == [True, False]

    def test_rows_spend_across_the_batches_of_one_response(self, tmp_path: Path):
        at.record_injected(SID, "again", "lane-steer", directory=tmp_path, now=T0)
        settled, pending = [_entry("again", T0 + 1)], [_entry("again", T0 + 2)]
        at.mark_automatic(SID, settled, pending, directory=tmp_path)
        assert ["auto" in settled[0], "auto" in pending[0]] == [True, False]

    def test_a_line_written_before_the_row_is_not_that_rows(self, tmp_path: Path):
        at.record_injected(SID, "later row", "lane-steer", directory=tmp_path, now=T0 + 60)
        entries = [_entry("later row", T0)]
        at.mark_automatic(SID, entries, directory=tmp_path)
        assert "auto" not in entries[0]

    def test_a_line_long_after_the_row_is_not_that_rows(self, tmp_path: Path):
        at.record_injected(SID, "old row", "lane-steer", directory=tmp_path, now=T0)
        entries = [_entry("old row", T0 + at.LEDGER_LAG_SECONDS + 1)]
        at.mark_automatic(SID, entries, directory=tmp_path)
        assert "auto" not in entries[0]

    def test_an_unreadable_ledger_marks_nothing_from_it(self, tmp_path: Path):
        at.ledger_path(SID, tmp_path).write_bytes(b"\xff\xfe")
        entries = [_entry("tick the lane", T0)]
        assert at.mark_automatic(SID, entries, directory=tmp_path) == 0
        assert "auto" not in entries[0]

    def test_a_board_answers_message_is_never_automatic(self, tmp_path: Path):
        text = "Answers from the Board (1 of 1):\n1. Ship it"
        entries = [_entry(text, T0)]
        at.mark_automatic(SID, entries, directory=tmp_path)
        assert "auto" not in entries[0]

    def test_a_typed_message_is_never_automatic(self, tmp_path: Path):
        entries = [_entry("what did the lanes find?", T0)]
        at.mark_automatic(SID, entries, directory=tmp_path)
        assert "auto" not in entries[0]

    def test_only_a_whole_doorbell_line_matches(self, tmp_path: Path):
        entries = [_entry(at.DOORBELL_LINE + " please", T0), _entry(" " + at.DOORBELL_LINE[1:], T0)]
        at.mark_automatic(SID, entries, directory=tmp_path)
        assert all("auto" not in e for e in entries)

    def test_other_kinds_sidechains_and_capped_turns_are_left_alone(self, tmp_path: Path):
        entries = [
            {"kind": "assistant", "text": at.DOORBELL_LINE, "timestamp": "2026-11-03T12:00:00Z"},
            _entry(at.DOORBELL_LINE, T0, sidechain=True),
            _entry(at.DOORBELL_LINE, T0, truncated=True),
        ]
        assert at.mark_automatic(SID, entries, directory=tmp_path) == 0

    def test_an_entry_already_marked_keeps_its_origin(self, tmp_path: Path):
        entries = [_entry(at.DOORBELL_LINE, T0, auto="compact-summary")]
        at.mark_automatic(SID, entries, directory=tmp_path)
        assert entries[0]["auto"] == "compact-summary"


# ------------------------------------------------------ the hook hold

HOLDS = (
    "SLOTS_IDLE=3 reason=no-eligible-rows: worker slots are free while plan rows wait.",
    "COMPACT_DUE percent=81. Refresh the handover log and the plan.",
)


def _hold(reason: str) -> List[Dict[str, Any]]:
    """What Copilot CLI 1.0.114 records when an ``agentStop`` hook holds a turn
    end: the hook's block, the prompt hooks, then the reason as a user message."""
    return [
        _event("hook.start", {"hookType": "agentStop", "input": {}}),
        _event("hook.end", {"hookType": "agentStop", "success": True,
                            "output": {"decision": "block", "reason": reason}}),
        _event("hook.start", {"hookType": "userPromptSubmitted", "input": {"prompt": reason}}),
        _event("hook.end", {"hookType": "userPromptSubmitted", "success": True}),
        _event("user.message", {"content": reason, "delivery": "queued"}),
    ]


def _marks(path: Path, entries: List[Dict[str, Any]]) -> List[Any]:
    at.mark_automatic(SID, entries, directory=path.parent, transcript=path)
    return [(e["text"], e.get("auto")) for e in entries if e["kind"] == "user"]


class TestHookHold:
    @pytest.mark.parametrize("reason", HOLDS)
    def test_a_recorded_hold_is_automatic_and_the_same_text_typed_is_not(
        self, tmp_path: Path, reason: str
    ):
        path = _write_jsonl(tmp_path / "events.jsonl", [
            _user("a real question"), _assistant("An answer."),
            *_hold(reason), _assistant("Dispatched."),
            _event("hook.end", {"hookType": "agentStop", "success": True}),
            _user(reason),
        ])
        # A page of 3 turns opens at the hold, so its block record is off the page.
        for limit in (3, 20):
            marked = _marks(path, st.transcript_page(path, limit=limit, flavor="copilot")["entries"])
            assert [m for m in marked if m[0] == reason] == [(reason, "hook-hold"), (reason, None)]

    def test_a_live_read_that_starts_after_the_block_still_marks_the_hold(self, tmp_path: Path):
        rows = _hold(HOLDS[0])
        path = _write_jsonl(tmp_path / "events.jsonl", rows[:-1])
        after = path.stat().st_size
        _write_jsonl(path, rows)
        tail = st.transcript_tail(path, after=after, flavor="copilot")
        assert _marks(path, tail["entries"] + tail["pending"]) == [(HOLDS[0], "hook-hold")]

    def test_the_board_exchange_never_shows_a_hold_as_the_users_message(self, tmp_path: Path):
        path = _write_jsonl(tmp_path / "events.jsonl", [
            _user("a real question"), _assistant("An answer."),
            *_hold(HOLDS[0]), _assistant("Dispatched."),
        ])
        exchange = copilot_last_exchange(path)
        assert exchange["assistant"]["text"] == "Dispatched."
        assert exchange["user"] is None


# ------------------------------------------------------ the endpoint


class TestEndpoint:
    def _serve(self, webapp_client, monkeypatch, tmp_path: Path, rows: List[Dict[str, Any]]):
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = [_live(kind="remote")]
        path = _write_jsonl(tmp_path / "t.jsonl", rows)
        monkeypatch.setattr(
            board, "state_row_for_session", lambda live, rows, sid: {"transcript_path": str(path)}
        )
        monkeypatch.setattr(audit, "_SESSIONS_DIR", tmp_path / "sessions")
        return client

    def test_a_page_marks_the_doorbell_turn_and_only_it(
        self, webapp_client, _bypass_gate, monkeypatch, tmp_path: Path
    ):
        client = self._serve(webapp_client, monkeypatch, tmp_path, [
            _user("a real question"),
            _assistant("An answer."),
            _user(at.DOORBELL_LINE),
            _assistant("Nothing new."),
        ])
        body = client.get("/api/claude-code/sessions/s1/transcript").json()
        users = [(e["text"], e.get("auto")) for e in body["entries"] if e["kind"] == "user"]
        assert users == [("a real question", None), (at.DOORBELL_LINE, "doorbell")]

    def test_a_page_marks_a_hook_hold(
        self, webapp_client, _bypass_gate, monkeypatch, tmp_path: Path
    ):
        client = self._serve(webapp_client, monkeypatch, tmp_path, [
            *_hold(HOLDS[0]), _assistant("Dispatched."),
        ])
        body = client.get("/api/claude-code/sessions/s1/transcript").json()
        assert [e.get("auto") for e in body["entries"] if e["kind"] == "user"] == ["hook-hold"]

    def test_a_page_marks_a_turn_from_the_ledger(
        self, webapp_client, _bypass_gate, monkeypatch, tmp_path: Path
    ):
        client = self._serve(webapp_client, monkeypatch, tmp_path, [
            _user("steer the lane"),
            _assistant("Done."),
        ])
        at.record_injected("s1", "steer the lane", "lane-steer", directory=audit.sessions_dir(), now=0)
        # The fixture timestamp is 2026-09-14; a row stamped in 1970 is outside the lag window.
        body = client.get("/api/claude-code/sessions/s1/transcript").json()
        assert all("auto" not in e for e in body["entries"])
        (audit.sessions_dir() / "s1.injected.log").unlink()
        at.record_injected(
            "s1", "steer the lane", "lane-steer", directory=audit.sessions_dir(),
            now=1_789_380_000.0,  # 2026-09-14T10:00:00Z, the fixture's stamp
        )
        body = client.get("/api/claude-code/sessions/s1/transcript?limit=41").json()
        marked = [e.get("auto") for e in body["entries"] if e["kind"] == "user"]
        assert marked == ["lane-steer"]
