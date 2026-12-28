"""Copilot sub-agents kept apart from the main conversation (#1557).

The fixture is synthetic, shaped on a CLI 1.0.129 run with one sync and one
background sub-agent: a sub-agent's own events carry a top-level ``agentId``,
its turn markers also ``data.parentToolCallId``, and the main agent's carry
neither.
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

from src.board.cards.exchange import copilot_last_exchange
from src.session_view.reading import subagents
from src.session_view.reading import transcript as st
from src.transcript_flavors.copilot import copilot_entries
from src.transcript_flavors.copilot_turn import turn_end_from_text
from tests.unit.transcript import test_background_tasks as bt
from tests.unit.transcript._support import _lines_of, _write_jsonl

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "copilot_subagents.jsonl"


def _copy(tmp_path: Path, keep_lines: int = 0) -> Path:
    path = tmp_path / "events.jsonl"
    if keep_lines:
        path.write_bytes(b"".join(FIXTURE.read_bytes().splitlines(True)[:keep_lines]))
    else:
        shutil.copy(FIXTURE, path)
    return path


def _texts(entries):
    return [(e["kind"], e.get("text") or e.get("name")) for e in entries]


def test_builder_tags_subagent_entries_and_launch_calls():
    entries = copilot_entries(_lines_of(FIXTURE))
    side = [e for e in entries if e.get("sidechain")]
    assert {e["subagent"] for e in side} == {"agent-sync-0001", "agent-bg-0002"}
    assert [e["kind"] for e in side if e["subagent"] == "agent-sync-0001"] == ["user", "tool_call", "assistant"]
    launches = [e["launch"] for e in entries if e.get("launch")]
    assert launches == [{"call_id": "call_task_a", "name": "reader-a"},
                        {"call_id": "call_task_b", "name": "reader-b"}]


def test_main_conversation_shows_only_main_turns_and_launch_lines(tmp_path):
    path = _copy(tmp_path)
    page = st.transcript_page(path, cache_size=0)
    kept, agents = subagents.main_conversation(path, page["entries"])
    assert _texts(kept) == [
        ("user", "Check both files with two sub-agents."),
        ("tool_call", "task"), ("tool_call", "task"),
        ("assistant", "a.py defines alpha and b.py defines gamma."),
    ]
    assert [(e["subagent_launch"]["name"], e["subagent_launch"]["status"]) for e in kept if e.get("launch")] == [
        ("reader-a", "done"), ("reader-b", "done")]
    assert [(a["id"], a["mode"], a["status"]) for a in agents] == [
        ("agent-sync-0001", "sync", "done"), ("agent-bg-0002", "background", "done")]


def test_background_status_follows_the_file_as_it_grows(tmp_path):
    # Cut before reader-b's subagent.completed: it is still running.
    path = _copy(tmp_path, keep_lines=16)
    assert [a["status"] for a in subagents.list_subagents(path)] == ["running", "running"]
    shutil.copy(FIXTURE, path)
    assert [a["status"] for a in subagents.list_subagents(path)] == ["done", "done"]


def test_subagent_conversation_by_agent_id_or_launch_call(tmp_path):
    path = _copy(tmp_path)
    by_call = subagents.subagent_conversation(path, "call_task_a")
    assert by_call["agent"]["name"] == "reader-a" and by_call["partial"] is False
    assert _texts(by_call["entries"]) == [
        ("user", "List what a.py defines."), ("tool_call", "view"), ("assistant", "a.py defines alpha.")]
    assert not any(e.get("sidechain") for e in by_call["entries"])
    assert _texts(subagents.subagent_conversation(path, "agent-bg-0002")["entries"]) == [
        ("user", "List what b.py defines."), ("assistant", "b.py defines gamma.")]
    assert subagents.subagent_conversation(path, "no-such-agent") is None


def test_unattributed_subagent_entries_stay_in_the_main_conversation(tmp_path, caplog):
    # An agentId no subagent.started line declared: shown rather than hidden.
    path = _write_jsonl(tmp_path / "events.jsonl", [
        {"type": "user.message", "data": {"content": "go"}, "timestamp": "t0"},
        {"type": "assistant.message", "data": {"content": "orphan reply"}, "agentId": "agent-x", "timestamp": "t1"},
    ])
    with caplog.at_level(logging.INFO, logger="src.session_view.reading.subagents"):
        kept, agents = subagents.main_conversation(path, copilot_entries(_lines_of(path)))
    assert _texts(kept) == [("user", "go"), ("assistant", "orphan reply")] and agents == []
    assert "no subagent.started line" in caplog.text


def test_session_without_subagents_reads_as_before(tmp_path):
    path = _write_jsonl(tmp_path / "events.jsonl", [
        {"type": "user.message", "data": {"content": "hi"}, "timestamp": "t0"},
        {"type": "assistant.message", "data": {"content": "hello"}, "timestamp": "t1"},
    ])
    entries = copilot_entries(_lines_of(path))
    kept, agents = subagents.main_conversation(path, entries)
    assert kept == entries and agents == []
    assert not any("sidechain" in e and e["sidechain"] for e in entries)


def test_older_cli_parent_tool_call_id_attributes_too(tmp_path):
    path = _write_jsonl(tmp_path / "events.jsonl", [
        {"type": "tool.execution_start", "data": {"toolCallId": "c1", "toolName": "task", "arguments": {"name": "n"}}},
        {"type": "subagent.started", "data": {"toolCallId": "c1", "agentDisplayName": "n"}},
        {"type": "assistant.message", "data": {"content": "inner", "parentToolCallId": "c1"}},
    ])
    kept, agents = subagents.main_conversation(path, copilot_entries(_lines_of(path)))
    assert _texts(kept) == [("tool_call", "task")] and agents[0]["call_id"] == "c1"
    assert _texts(subagents.subagent_conversation(path, "c1")["entries"]) == [("assistant", "inner")]


def test_board_exchange_quotes_the_main_agent_not_a_subagent(tmp_path):
    # Cut where only the sub-agents have replied: the main agent has said nothing yet.
    path = _copy(tmp_path, keep_lines=18)
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[-1])["agentId"] == "agent-sync-0001"
    assert copilot_last_exchange(path)["available"] is False
    assert copilot_last_exchange(_copy(tmp_path))["assistant"]["text"] == "a.py defines alpha and b.py defines gamma."


def test_turn_state_ignores_what_a_subagent_wrote():
    # At every point of the log, sync and background, the turn reads as if only
    # the main agent's events (and its subagent.* records) had been written.
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    main = [not (e.get("agentId") and not e["type"].startswith("subagent.")) for e in map(json.loads, lines)]
    for end in range(1, len(lines) + 1):
        own = [line for line, keep in zip(lines[:end], main) if keep]
        assert turn_end_from_text("\n".join(lines[:end])) == turn_end_from_text("\n".join(own)), end


_ROUTE = "/api/claude-code/sessions/s1"
_bypass_gate = bt._bypass_gate


def test_routes_split_the_page_and_serve_one_subagent(webapp_client, _bypass_gate, monkeypatch, tmp_path):
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/claude-code/sessions/abc/subagents") == "passkey"
    client, _, overrides = webapp_client
    bt._serve(overrides, monkeypatch, _copy(tmp_path), agent="copilot")
    page = client.get(_ROUTE + "/transcript").json()
    assert [e["kind"] for e in page["entries"]] == ["user", "tool_call", "tool_call", "assistant"]
    assert [a["name"] for a in page["subagents"]] == ["reader-a", "reader-b"]
    listed = client.get(_ROUTE + "/subagents").json()
    assert [a["status"] for a in listed["subagents"]] == ["done", "done"]
    one = client.get(_ROUTE + "/subagents", params={"agent": "call_task_b"}).json()
    assert one["agent"]["mode"] == "background" and one["entries"][-1]["text"] == "b.py defines gamma."
    assert client.get(_ROUTE + "/subagents", params={"agent": "nope"}).json()["reason"] == "subagent_not_found"


def test_a_page_without_subagents_carries_no_list(webapp_client, _bypass_gate, monkeypatch, tmp_path):
    client, _, overrides = webapp_client
    path = _write_jsonl(tmp_path / "events.jsonl", [
        {"type": "user.message", "data": {"content": "hi"}, "timestamp": "t0"},
        {"type": "assistant.message", "data": {"content": "hello"}, "timestamp": "t1"},
    ])
    bt._serve(overrides, monkeypatch, path, agent="copilot")
    assert "subagents" not in client.get(_ROUTE + "/transcript").json()
