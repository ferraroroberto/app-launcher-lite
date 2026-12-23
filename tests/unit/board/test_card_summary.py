"""A worker card says what it is doing, why it stopped and what it needs, from facts only."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.board.cards import card_summary
from src.board.live import tail_cache
from tests.unit.board._support import _iso, _live


def _ev(kind: str, **data) -> str:
    return json.dumps({"type": kind, "data": data, "timestamp": "2026-12-07T10:00:00Z"})


def _log(*events: str) -> str:
    return "\n".join(events) + "\n"


_ASK = {"message": "Which database should the lane use?", "requestedSchema": {"properties": {}}}


@pytest.fixture(autouse=True)
def _fresh_caches():
    tail_cache.clear()
    card_summary.clear()
    yield
    tail_cache.clear()
    card_summary.clear()


def _line(status: str, *events: str, **kw) -> dict:
    return card_summary.compose(status, card_summary.facts_from_text(_log(*events)), **kw)


def test_a_working_card_names_what_it_is_doing():
    got = _line(
        "working", _ev("user.message", content="go"),
        _ev("assistant.message", content="**Drafting the report**, 3 of 5 sections. More follows.\n\nDetail."),
    )
    assert got == {"tone": "doing", "line": "Drafting the report, 3 of 5 sections.", "needs": None}


def test_a_stopped_card_says_why_it_stopped():
    got = _line(
        "awaiting-input", _ev("user.message", content="go"),
        _ev("assistant.message", content="Needs an e2e suite or relaxed criteria. Work saved, not merged."),
    )
    assert got["tone"] == "stopped"
    assert got["line"] == "Stopped: Needs an e2e suite or relaxed criteria."
    assert _line("idle-finished", _ev("assistant.message", content="All done."))["line"] == "Last said: All done."


def test_a_prompt_newer_than_the_text_leaves_no_line():
    """The reply answered an earlier prompt, so it is never shown as current."""
    got = _line(
        "working", _ev("assistant.message", content="Finished the old thing."),
        _ev("user.message", content="now do this"),
    )
    assert got == {"tone": None, "line": None, "needs": None}


def test_a_sub_agents_text_is_not_the_cards_and_autopilots_summary_is():
    sub = _ev("assistant.message", content="Sub-agent chatter.", parentToolCallId="t1")
    assert card_summary.facts_from_text(_log(sub)).text is None
    # Copilot CLI 1.0.117 marks a sub-agent's own events with a top-level agentId instead
    own = json.dumps({"type": "assistant.message", "agentId": "a1", "data": {"content": "Sub-agent chatter."}})
    parent = _ev("assistant.message", content="Parent said this.")
    assert card_summary.facts_from_text(_log(parent, own)).text == "Parent said this."
    assert card_summary.facts_from_text(_log(own)).text is None
    done = _ev("tool.execution_start", toolCallId="c", toolName="task_complete", arguments={"summary": "Merged. Done."})
    assert card_summary.facts_from_text(_log(sub, done)).text == "Merged. Done."


def test_a_pending_question_is_what_the_owner_is_asked():
    got = _line(
        "awaiting-decision", _ev("user.message", content="go"),
        _ev("tool.execution_start", toolCallId="q", toolName="ask_user", arguments=_ASK),
    )
    assert got["needs"] == "Which database should the lane use?"
    assert got["line"] == "Waiting for your answer"


def test_a_pending_permission_is_what_a_working_card_waits_on():
    """A write prompt arrives mid-turn, so the hook still says `working`; the log is the only witness."""
    asked = _ev(
        "permission.requested", requestId="r1",
        permissionRequest={"kind": "write", "intention": "Update file", "fileName": "<root>\\notes\\mathy.py"},
    )
    prompt = _ev("user.message", content="go")
    said = _ev("assistant.message", content="Editing.")
    assert _line("working", prompt, said, asked) == {
        "tone": "stopped", "line": "Waiting for permission: Update file mathy.py",
        "needs": "Approve or deny it in the session",
    }
    answered = _ev("permission.completed", requestId="r1", result={"kind": "approved"})
    got = _line("working", prompt, said, asked, answered)
    assert got["line"] == "Editing." and got["needs"] is None
    # a permission asked before the newest prompt belongs to an earlier turn
    assert _line("working", asked, _ev("user.message", content="next"))["needs"] is None
    # a stopped card keeps its own reason: the turn is over, so no request is open
    assert _line("idle-finished", _ev("assistant.message", content="Done."), asked)["line"] == "Last said: Done."


def test_a_question_left_open_mid_turn_is_what_a_working_card_waits_on():
    """`ask_user` holds the turn open, so no `agentStop` fires and the hook still says `working`."""
    ask = _ev("tool.execution_start", toolCallId="q1", toolName="ask_user", arguments=_ASK)
    prompt = _ev("user.message", content="go")
    opening = _ev("assistant.message", content="I will look at the modules first.")
    assert _line("working", prompt, opening, ask) == {
        "tone": "stopped", "line": "Waiting for your answer", "needs": "Which database should the lane use?",
    }
    done = _ev("tool.execution_complete", toolCallId="q1", success=True)
    assert _line("working", prompt, opening, ask, done)["line"] == "I will look at the modules first."


def test_a_permission_with_no_file_names_its_kind_and_never_a_path_or_command():
    asked = _ev(
        "permission.requested", requestId="r2",
        permissionRequest={"kind": "shell", "fullCommandText": "rm -rf C:\\secret"},
    )
    got = _line("working", _ev("user.message", content="go"), asked)
    assert got["line"] == "Waiting for permission: shell"
    assert "secret" not in json.dumps(got)


def test_a_failed_turn_gives_its_recorded_reason_and_the_fix():
    got = _line(
        "turn-failed", _ev("user.message", content="go"), _ev("assistant.turn_start"),
        _ev("session.error", message="rate limited"), _ev("assistant.turn_end"),
    )
    assert got["line"] == "Stopped: the turn failed (rate limited)"
    assert got["needs"] == "Send the message again"


def test_the_folder_trust_dialog_names_the_folder_and_unknown_says_nothing():
    got = card_summary.compose("unknown", None, folder_trust="repo-a")
    assert got["needs"] == "Trust the folder repo-a" and got["tone"] == "stopped"
    assert card_summary.compose("unknown", None)["line"] is None
    assert card_summary.compose("working", None)["line"] is None  # an unreadable log: no summary


def test_a_long_first_sentence_is_cut_to_one_line():
    line = card_summary.gist("word " * 80)
    assert len(line) <= card_summary.LINE_CAP and line.endswith("…")


def test_an_unchanged_log_is_read_once_and_a_changed_one_again(tmp_path, monkeypatch):
    path = tmp_path / "events.jsonl"
    path.write_text(_log(_ev("assistant.message", content="First.")), encoding="utf-8")
    reads = []
    real = tail_cache.read_tail
    monkeypatch.setattr(card_summary.tail_cache, "read_tail", lambda *a: reads.append(a) or real(*a))
    assert [card_summary.turn_facts(path).text for _ in range(5)] == ["First."] * 5
    assert len(reads) == 1
    with path.open("a", encoding="utf-8") as fh:
        fh.write(_ev("assistant.message", content="Second.") + "\n")
    assert card_summary.turn_facts(path).text == "Second."
    assert len(reads) == 2
    assert card_summary.turn_facts(tmp_path / "gone.jsonl") is None
    assert card_summary.turn_facts(None) is None


_ROWS = {"r#7": {"repo": "r", "number": 7, "branch": "feat/7-x", "owner_session_id": "s1"}}
_MRS = [
    {"repo": "R", "number": 3, "url": "https://forge/r/-/merge_requests/3", "source_branch": "feat/7-x"},
    {"repo": "r", "number": 4, "url": "https://forge/r/-/merge_requests/4", "source_branch": "other"},
]


def test_the_merge_request_is_the_open_one_on_the_lanes_branch():
    issue = card_summary.lane_issue("s1", _ROWS)
    assert issue == {"repo": "r", "number": 7, "branch": "feat/7-x"}
    assert card_summary.merge_request_for(issue, _MRS) == {"number": 3, "url": _MRS[0]["url"]}
    assert card_summary.lane_issue("s2", _ROWS) is None
    assert card_summary.merge_request_for({**issue, "branch": "feat/none"}, _MRS) is None
    assert card_summary.merge_request_for({**issue, "branch": ""}, _MRS) is None


def test_annotate_summarises_live_copilot_workers_only(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text(_log(_ev("user.message", content="go"), _ev("assistant.message", content="Running tests.")),
                    encoding="utf-8")
    cards = [
        {"session_id": "s1", "agent": "copilot", "status": "working", "state_sid": "t1"},
        {"session_id": "s2", "agent": "copilot", "status": "working", "state_sid": None},
        {"session_id": None, "agent": "copilot", "status": "working"},
        {"session_id": "s3", "agent": "claude", "status": "working"},
    ]
    card_summary.annotate(cards, {"t1": {"transcript_path": str(path)}}, _ROWS, _MRS)
    assert cards[0]["summary"] == {
        "tone": "doing", "line": "Running tests.", "needs": None, "ref": "r#7",
        "mr": {"number": 3, "url": _MRS[0]["url"]}, "plan": None, "permission": None,
    }
    assert cards[1]["summary"]["line"] is None and cards[1]["summary"]["mr"] is None
    assert "summary" not in cards[2] and "summary" not in cards[3]


def test_a_working_card_with_no_hook_transcript_reads_the_log_the_launcher_locates(tmp_path, monkeypatch):
    """Only `agentStop` records a transcript path, so a lane's first turn has none until it ends."""
    path = tmp_path / "events.jsonl"
    path.write_text(_log(_ev("user.message", content="go"), _ev("assistant.message", content="Reading the modules.")),
                    encoding="utf-8")
    asked = []

    def locate(session, fresh=False):
        asked.append(session["session_id"])
        return path

    monkeypatch.setattr(card_summary.copilot_session, "event_log", locate)
    card = {"session_id": "s1", "agent": "copilot", "status": "working", "state_sid": "t1"}
    card_summary.annotate([card], {"t1": {"transcript_path": None}}, _ROWS, _MRS)
    assert card["summary"]["line"] == "Reading the modules."
    assert asked == ["s1"]
    # a path the hook recorded is never second-guessed
    card = {"session_id": "s1", "agent": "copilot", "status": "working", "state_sid": "t1"}
    card_summary.annotate([card], {"t1": {"transcript_path": str(path)}}, _ROWS, _MRS)
    assert asked == ["s1"]


def test_the_board_poll_carries_each_cards_summary(webapp_client, monkeypatch, tmp_path):
    from app.webapp.routers.board import board as board_router
    from src.clients import gitlab as forge

    client, app, overrides = webapp_client
    now = datetime.now(timezone.utc)
    events = tmp_path / "events.jsonl"
    events.write_text(_log(_ev("user.message", content="go"),
                           _ev("assistant.message", content="Waiting on your call. Pick one.")), encoding="utf-8")
    overrides["session"].list_sessions.return_value = [
        _live("live-1", "E:/stubfolder/repo-a", 20, agent="copilot"),
    ]
    state_file = Path(app.state.webapp_config.sessions_state_file)
    state_file.write_text(json.dumps({"t-uuid": {
        "project": "repo-a", "status": "needs-you", "agent": "copilot", "cwd": "E:/stubfolder/repo-a",
        "launcher_session_id": "live-1", "transcript_path": str(events),
        "updated_at": _iso(now - timedelta(minutes=3)),
    }}), encoding="utf-8")
    state_file.with_name("active-issues.json").write_text(json.dumps({"repo-a#9": {
        "repo": "repo-a", "number": 9, "branch": "feat/9-x", "started_at": _iso(now),
        "owner_session_id": "live-1",
    }}), encoding="utf-8")
    snapshot = forge.snapshot()
    monkeypatch.setattr(board_router.forge, "snapshot", lambda: {
        **snapshot,
        "prs": [{"kind": "pr", "repo": "repo-a", "number": 12, "url": "https://forge/pr/12",
                 "source_branch": "feat/9-x"}],
    })

    card = client.get("/api/board").json()["columns"]["your_turn"][0]
    assert card["summary"]["ref"] == "repo-a#9"
    assert card["summary"]["line"] == "Stopped: Waiting on your call."
    assert card["summary"]["mr"] == {"number": 12, "url": "https://forge/pr/12"}
