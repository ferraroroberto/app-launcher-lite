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

import pytest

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


def _usage(prompt: int, nano: int) -> dict:
    return {"type": "session.usage_record", "agentId": "a1", "data": {"usage": {
        "inputTokens": prompt, "maxPromptTokens": 200_000, "copilotUsage": {"totalNanoAiu": nano}}}}


_RUN = [
    {"type": "tool.execution_start", "data": {"toolCallId": "c1", "toolName": "task", "arguments": {"name": "n"}}},
    {"type": "subagent.started", "agentId": "a1", "data": {"toolCallId": "c1", "agentDisplayName": "n", "model": "m-1"}},
    {"type": "subagent.configured", "agentId": "a1", "data": {"model": "m-1", "reasoningEffort": "low"}},
    {"type": "user.message", "agentId": "a1", "data": {"content": "edit x, see https://sub.example.com/a"}},
    _usage(20_000, 4_000_000),
    {"type": "tool.execution_start", "agentId": "a1", "data": {
        "toolCallId": "t1", "toolName": "create", "arguments": {"path": "x.py", "file_text": "x = 1\n"}}},
]
_REST = [
    {"type": "tool.execution_complete", "agentId": "a1", "data": {
        "toolCallId": "t1", "success": True, "result": {"content": "ok"}}},
    _usage(50_000, 8_000_000),
    {"type": "assistant.message", "agentId": "a1", "data": {"content": "done"}},
    {"type": "subagent.completed", "agentId": "a1", "data": {
        "toolCallId": "c1", "totalToolCalls": 1, "totalTokens": 70_100, "durationMs": 4434}},
]
_MAIN = [
    {"type": "tool.execution_start", "data": {
        "toolCallId": "m1", "toolName": "create", "arguments": {"path": "main.py", "file_text": "m = 1\n"}}},
    {"type": "tool.execution_complete", "data": {"toolCallId": "m1", "success": True, "result": {"content": "ok"}}},
    {"type": "assistant.message", "data": {"content": "see https://main.example.com/b"}},
]


def test_an_open_subagent_is_read_on_from_its_cursor(tmp_path):
    path = _write_jsonl(tmp_path / "events.jsonl", _RUN)
    first = subagents.subagent_conversation(path, "a1")
    # The running step may still change, so the next read starts at it.
    assert first["tail"] == first["entries"][-1]["offset"] < first["rev"]
    facts = {k: first["agent"][k] for k in ("model", "effort", "context_percent", "ai_credits")}
    assert facts == {"model": "m-1", "effort": "low", "context_percent": 10, "ai_credits": 0.004}
    assert "tokens" not in first["agent"]
    # Another agent's lines are not news for this one.
    _write_jsonl(path, _RUN + _MAIN)
    assert subagents.subagent_conversation(path, "a1", after=first["tail"], rev=first["rev"]) == {"changed": False}
    _write_jsonl(path, _RUN + _MAIN + _REST)
    more = subagents.subagent_conversation(path, "a1", after=first["tail"], rev=first["rev"])
    assert _texts(more["entries"]) == [("tool_call", "create"), ("assistant", "done")]
    assert more["entries"][0]["result"] == "ok" and more["tail"] == more["rev"] and more["after"] == first["tail"]
    assert {k: more["agent"][k] for k in ("status", "tool_calls", "tokens", "duration_ms", "context_percent")} == {
        "status": "done", "tool_calls": 1, "tokens": 70_100, "duration_ms": 4434, "context_percent": 25}


def test_a_log_without_figures_serves_none_and_a_cut_read_no_spend(tmp_path, monkeypatch):
    assert not {"model", "effort", "context_percent", "ai_credits", "tokens"} & set(
        subagents.subagent_conversation(_copy(tmp_path), "agent-sync-0001")["agent"])
    monkeypatch.setattr(subagents, "CONVERSATION_BYTE_CAP", 700)
    path = _write_jsonl(tmp_path / "cut.jsonl", _RUN + _REST)
    cut = subagents.subagent_conversation(path, "a1")
    assert cut["partial"] and cut["agent"]["model"] == "m-1"
    assert not {"context_percent", "ai_credits"} & set(cut["agent"])


def test_routes_carry_the_open_subagent_and_narrow_to_it(webapp_client, _bypass_gate, monkeypatch, tmp_path):
    client, _, overrides = webapp_client
    path = _write_jsonl(tmp_path / "events.jsonl", _RUN + _MAIN + _REST)
    bt._serve(overrides, monkeypatch, path, agent="copilot")
    tick = {"after": path.stat().st_size, "size": path.stat().st_size}
    assert "subagent" not in client.get(_ROUTE + "/transcript", params=tick).json()
    ridden = client.get(_ROUTE + "/transcript", params={**tick, "agent": "a1"}).json()["subagent"]
    assert ridden["entries"][-1]["text"] == "done"
    quiet = client.get(_ROUTE + "/transcript", params={**tick, "agent": "a1", "agent_rev": ridden["rev"]}).json()
    assert "subagent" not in quiet
    only = {"subagent": "a1"}
    files = client.get(_ROUTE + "/changed-files", params=only).json()["files"]
    assert [f["path"].rsplit("/", 1)[-1] for f in files] == ["x.py"]
    diff = _ROUTE + "/changed-files/diff"
    assert len(client.get(diff, params={**only, "path": files[0]["key"]}).json()["steps"]) == 1
    links = client.get(_ROUTE + "/links", params=only).json()
    assert [link["url"] for g in links["groups"] for link in g["links"]] == ["https://sub.example.com/a"]
    assert client.get(_ROUTE + "/links", params={"subagent": "nope"}).json()["reason"] == "subagent_not_found"


def _long_run(turns: int = 5, own: int = 400, *, finished: bool = True) -> list:
    """``turns`` main exchanges, then one sub-agent writing ``own`` lines of
    8 KB each: well past a page's byte cap."""
    events = []
    for i in range(turns):
        events += [{"type": "user.message", "data": {"content": f"ask {i}"}},
                   {"type": "assistant.message", "data": {"content": f"reply {i}"}}]
    events += [_RUN[0], _RUN[1]]
    events += [{"type": "assistant.message", "agentId": "a1", "data": {"content": f"{i} " + "x" * 8_000}}
               for i in range(own)]
    if finished:
        events += [_REST[-1], {"type": "assistant.message", "data": {"content": "all done"}}]
    return events


def test_a_long_subagent_run_does_not_shorten_the_main_page(webapp_client, _bypass_gate, monkeypatch, tmp_path):
    client, _, overrides = webapp_client
    path = _write_jsonl(tmp_path / "events.jsonl", _long_run())
    bt._serve(overrides, monkeypatch, path, agent="copilot")
    page = client.get(_ROUTE + "/transcript", params={"limit": 8}).json()
    assert [e.get("text") or e["name"] for e in page["entries"]] == [
        "reply 1", "ask 2", "reply 2", "ask 3", "reply 3", "ask 4", "reply 4", "task", "all done"]
    assert page["entries"][-2]["subagent_launch"]["status"] == "done"
    older = client.get(_ROUTE + "/transcript", params={"limit": 8, "before": page["next_cursor"]}).json()
    assert [e["text"] for e in older["entries"]] == ["ask 0", "reply 0", "ask 1"]
    assert older["next_cursor"] is None


def test_a_running_subagent_leaves_the_live_tail_at_the_end(webapp_client, _bypass_gate, monkeypatch, tmp_path):
    client, _, overrides = webapp_client
    path = _write_jsonl(tmp_path / "events.jsonl", _long_run(finished=False))
    bt._serve(overrides, monkeypatch, path, agent="copilot")
    page = client.get(_ROUTE + "/transcript").json()
    assert page["entries"][0]["text"] == "ask 0" and page["entries"][-1]["name"] == "task"
    # A cursor left at the last main line would be past the tail's byte cap.
    tick = client.get(_ROUTE + "/transcript", params={"after": page["tail"], "size": page["size"]}).json()
    assert tick["reset"] is False


def test_a_run_past_the_read_ceiling_still_hands_back_a_cursor(webapp_client, _bypass_gate, monkeypatch, tmp_path):
    client, _, overrides = webapp_client
    monkeypatch.setattr(st, "REQUEST_READ_CEILING", st.WINDOW_BYTES)
    path = _write_jsonl(tmp_path / "events.jsonl", _long_run(finished=False))
    bt._serve(overrides, monkeypatch, path, agent="copilot")
    page = client.get(_ROUTE + "/transcript").json()
    assert page["entries"] == [] and 0 < page["next_cursor"] < page["size"]


def _batch(name: str, steps: int, *, mode: str = "sync", width: int = 10) -> list:
    """One sub-agent's launch, its ``steps`` view calls and its end, then a sync launch's result."""
    call, agent = f"call-{name}", f"agent-{name}"
    done = {"type": "tool.execution_complete", "data": {"toolCallId": call, "success": True, "result": {"content": "ok"}}}
    own = [event for i in range(steps) for event in (
        {"type": "tool.execution_start", "agentId": agent,
         "data": {"toolCallId": f"{name}-{i}", "toolName": "view", "arguments": {"path": "a.py"}}},
        {"type": "tool.execution_complete", "agentId": agent,
         "data": {"toolCallId": f"{name}-{i}", "success": True, "result": {"content": "x" * width}}})]
    return [
        {"type": "tool.execution_start", "timestamp": "2026-09-17T10:00:01Z",
         "data": {"toolCallId": call, "toolName": "task", "arguments": {"name": name}}},
        {"type": "subagent.started", "agentId": agent, "timestamp": "2026-09-17T10:00:02Z",
         "data": {"toolCallId": call, "agentDisplayName": name, "executionMode": mode}},
        *([] if mode == "sync" else [done, {"type": "assistant.message", "data": {"content": "Waiting for it."}}]),
        *own,
        {"type": "subagent.completed", "agentId": agent, "data": {"toolCallId": call}},
        *([done] if mode == "sync" else []),
    ]


_ASK = {"type": "user.message", "data": {"content": "go"}, "timestamp": "2026-09-17T10:00:00Z"}


def test_a_finished_subagents_result_does_not_rebuild_its_whole_run(tmp_path, monkeypatch):
    # The result is the newest line and its call lies before the whole run: the
    # open chat's read waits for this, so nothing new shows while it is slow.
    steps = 200
    path = _write_jsonl(tmp_path / "events.jsonl", [_ASK, *_batch("one", steps)])
    built = []
    _, line_key, errors = st.FLAVORS["copilot"]
    monkeypatch.setitem(st.FLAVORS, "copilot", (
        lambda lines, **kw: built.append(len(lines)) or copilot_entries(lines, **kw), line_key, errors))
    assert subagents.session_activity(path)["actions"] == 1
    page = st.transcript_page(path, skip=subagents.known_keys(path), cache_size=0)
    assert [e["kind"] for e in page["entries"]] == ["user", "tool_call"]
    assert sum(built) < steps


def test_a_page_never_hands_out_a_cursor_the_live_read_must_reset(tmp_path):
    path = _write_jsonl(tmp_path / "events.jsonl", [_ASK, *_batch("one", 30, width=90_000)])
    assert path.stat().st_size > st.REQUEST_BYTE_CAP
    keys = subagents.known_keys(path)
    page = st.transcript_page(path, skip=keys, cache_size=0)
    assert page["entries"][-1]["result"] == "ok"
    with path.open("a", encoding="utf-8", newline="\n") as log:
        log.write(json.dumps({"type": "assistant.message", "data": {"content": "next"}}) + "\n")
    tail = st.transcript_tail(path, after=page["tail"], size=page["size"], skip=keys)
    assert tail["reset"] is False
    assert _texts(tail["entries"] + tail["pending"]) == [("assistant", "next")]


@pytest.mark.parametrize("mode", ["sync", "background"])
def test_the_strip_says_working_while_a_subagent_runs(tmp_path, mode):
    run = _batch("one", 3, mode=mode)
    ended = next(i for i, event in enumerate(run) if event["type"] == "subagent.completed")
    path = _write_jsonl(tmp_path / "events.jsonl", [_ASK, *run[:ended]])
    written = path.stat().st_mtime
    running = subagents.session_activity(path, now=written)
    assert running == {"since": _ASK["timestamp"], "actions": 1, "last": "1 sub-agent running", "working": True}
    # An interrupted sub-agent never logs its end: the same limit as an interrupted turn.
    assert not subagents.session_activity(path, now=written + st.ACTIVITY_FRESH_S + 1)["working"]
    _write_jsonl(path, [_ASK, *run, {"type": "assistant.message", "data": {"content": "All done."}}])
    assert subagents.session_activity(path, now=path.stat().st_mtime)["working"] is False


def test_a_later_batch_reaches_the_open_chat_on_its_live_reads(webapp_client, _bypass_gate, monkeypatch, tmp_path):
    client, _, overrides = webapp_client
    events = [_ASK, *_batch("one", 4), *_batch("two", 4, mode="background")]
    path = _write_jsonl(tmp_path / "events.jsonl", events[:2])
    bt._serve(overrides, monkeypatch, path, agent="copilot")
    body = client.get(_ROUTE + "/transcript").json()
    settled, status = [e for e in body["entries"] if e.get("offset", 0) < body["tail"]], {}
    for end in range(3, len(events) + 1):
        _write_jsonl(path, events[:end])
        body = client.get(_ROUTE + "/transcript", params={"after": body["tail"], "size": body["size"]}).json()
        settled += body["entries"]
        shown = [e["launch"]["name"] for e in settled + body["pending"] if e.get("launch")]
        launched = [e["data"]["arguments"]["name"] for e in events[:end] if e["data"].get("toolName") == "task"]
        assert shown == launched, end
        status = {a["name"]: a["status"] for a in body.get("subagents", [])} or status
        if "running" in status.values():
            assert body["activity"]["last"] == "1 sub-agent running" and body["activity"]["working"], end
    assert status == {"one": "done", "two": "done"} and body["activity"]["working"] is False
