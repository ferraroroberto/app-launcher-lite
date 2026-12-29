"""The Board drawer's Pause, Continue and Restart: the store, the card block, the evidence and the routes."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timezone
from typing import Any, Dict, List

import pytest

from app.webapp.routers.board import board_lane
from app.webapp.routers.sessions import session_restart as restart_router
from src.board.cards import card_status, lane_steer
from src.clients.session import SessionHostError
from src.session_view.reading import transcript_locate
from tests._pc_trust import treat_testclient_as_pc

SENT_AT = 1_000_000.0
CONVERSATION = "11111111-2222-3333-4444-555555555555"
PAUSE = lane_steer.STEER_TEXT[lane_steer.PAUSE]


def _card(**extra: Any) -> Dict[str, Any]:
    card = {"session_id": "s1", "kind": "pty", "agent": "copilot", "label": "", "alive": True,
            "status": card_status.WORKING, "age_seconds": 5, "state_sid": CONVERSATION}
    card.update(extra)
    return card


@pytest.mark.parametrize("verdict, delivery", [
    ({"submit_state": "confirmed"}, lane_steer.DELIVERED),
    ({"submit_state": "pending"}, lane_steer.PENDING),
    ({"submit_state": "unconfirmed"}, lane_steer.UNCONFIRMED),
    ({"submit_state": "not_submitted"}, lane_steer.FAILED),
    ({"delivered": True}, lane_steer.DELIVERED),
    ({}, lane_steer.UNCONFIRMED),
])
def test_delivery_keeps_each_verdict_apart(verdict, delivery):
    assert lane_steer.delivery_of(verdict) == delivery


def test_the_store_remembers_clears_and_drops_corrupt_or_stale_rows(tmp_path):
    path = tmp_path / "pauses.json"
    lane_steer.record_pause("s1", lane_steer.DELIVERED, path=path)
    assert lane_steer.read_pauses(path)["s1"]["delivery"] == lane_steer.DELIVERED
    assert lane_steer.clear_pause("s1", path=path) is True
    assert lane_steer.clear_pause("s1", path=path) is False
    path.write_text("{not json", encoding="utf-8")
    assert lane_steer.read_pauses(path) == {}
    path.write_text(json.dumps({"old": {"sent_at": SENT_AT, "delivery": "delivered"},
                                "odd": {"sent_at": SENT_AT, "delivery": "sideways"}}), encoding="utf-8")
    assert lane_steer.read_pauses(path, now=SENT_AT + lane_steer.MAX_AGE_S + 1) == {}
    assert list(lane_steer.read_pauses(path, now=SENT_AT)) == ["old"]


def test_paused_only_once_the_turn_ended_after_the_send():
    record = {"sent_at": SENT_AT, "delivery": lane_steer.DELIVERED}
    assert lane_steer.pause_state(record, card_status.WORKING, 0, SENT_AT + 30) == "sent"
    assert lane_steer.pause_state(record, card_status.IDLE, 60, SENT_AT + 30) == "sent"
    assert lane_steer.pause_state(record, card_status.IDLE, 10, SENT_AT + 30) == "paused"
    assert lane_steer.pause_state(record, card_status.IDLE, None, SENT_AT + 30) == "sent"
    for delivery in (lane_steer.FAILED, lane_steer.UNCONFIRMED):
        assert lane_steer.pause_state({"sent_at": SENT_AT, "delivery": delivery},
                                      card_status.IDLE, 1, SENT_AT + 30) == delivery


def test_annotate_offers_restart_on_a_lane_only_and_no_row_to_the_chief():
    cards = [_card(), _card(session_id="s2"), _card(session_id="s3", label="chief"),
             _card(session_id="s4", label="telegram:home"), _card(session_id="s5", alive=False)]
    lane_steer.annotate(cards, {"s1", "s3"}, {}, now=SENT_AT)
    assert cards[0]["steer"] == {"lane": True, "disabled": None, "restart": None, "pause": None}
    assert cards[1]["steer"]["restart"] == "Only a chief lane can be restarted"
    assert [c["steer"] for c in cards[2:]] == [None, None, None]
    unknown = [_card()]
    lane_steer.annotate(unknown, None, {}, now=SENT_AT)
    assert unknown[0]["steer"]["lane"] is None and "can't be read" in unknown[0]["steer"]["restart"]


def test_annotate_disables_a_detached_session_with_the_reason():
    cards = [_card(kind="remote")]
    lane_steer.annotate(cards, {"s1"}, {}, now=SENT_AT)
    reason = "Detached session: steer it from its own console on the PC"
    assert cards[0]["steer"]["disabled"] == reason == cards[0]["steer"]["restart"]


# ------------------------------------------------- Copilot event-log evidence


def _event(kind: str, stamp: float, **data: Any) -> str:
    iso = datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace("+00:00", "Z")
    return json.dumps({"type": kind, "data": data, "id": "e", "parentId": None, "timestamp": iso})


def _log(tmp_path, *lines: str):
    path = tmp_path / "events.jsonl"
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def test_the_newest_user_message_decides_whether_the_pause_was_taken(tmp_path):
    # A long turn's output after the prompt does not hide it.
    bulk = _event("model.messages_snapshot", SENT_AT + 3, messages="x" * 600_000)
    taken = _log(tmp_path, _event("user.message", SENT_AT + 2, content=PAUSE), bulk,
                 _event("assistant.turn_end", SENT_AT + 9))
    assert lane_steer.steer_taken(taken, PAUSE, SENT_AT) is True
    later = _log(tmp_path, _event("user.message", SENT_AT + 2, content=PAUSE),
                 _event("user.message", SENT_AT + 40, content=lane_steer.STEER_TEXT["continue"]))
    assert lane_steer.steer_taken(later, PAUSE, SENT_AT) is False
    older = _log(tmp_path, _event("user.message", SENT_AT - 600, content=PAUSE))
    assert lane_steer.steer_taken(older, PAUSE, SENT_AT) is False
    assert lane_steer.steer_taken(tmp_path / "missing.jsonl", PAUSE, SENT_AT) is False
    assert lane_steer.steer_taken(None, PAUSE, SENT_AT) is False


def test_a_sub_agent_prompt_does_not_hide_the_pause(tmp_path):
    prompt = json.loads(_event("user.message", SENT_AT + 5, content="look around"))
    path = _log(tmp_path, _event("user.message", SENT_AT + 2, content=PAUSE),
                json.dumps({**prompt, "agentId": "agent-1"}))
    assert lane_steer.steer_taken(path, PAUSE, SENT_AT) is True


def test_a_taken_unconfirmed_pause_reads_sent_then_paused(tmp_path):
    path = _log(tmp_path, _event("user.message", SENT_AT + 1, content=PAUSE))
    records = {"s1": {"sent_at": SENT_AT, "delivery": lane_steer.UNCONFIRMED, "reason": "unverified"}}
    rows = {CONVERSATION: {"transcript_path": str(path)}}
    idle = [_card(status=card_status.IDLE, age_seconds=10)]
    taken = lane_steer.taken_pauses(idle, rows, records)
    assert taken == {"s1"}
    lane_steer.annotate(idle, set(), records, taken=taken, now=SENT_AT + 30)
    assert idle[0]["steer"]["pause"]["state"] == "paused"
    working = [_card()]
    lane_steer.annotate(working, set(), records, taken=taken, now=SENT_AT + 30)
    assert working[0]["steer"]["pause"]["state"] == "sent"
    untaken = [_card(status=card_status.IDLE, age_seconds=10)]
    lane_steer.annotate(untaken, set(), records, now=SENT_AT + 30)
    assert untaken[0]["steer"]["pause"] == {"state": "unconfirmed", "sent_at": SENT_AT, "reason": "unverified"}


# ------------------------------------------------------------------ routes


@pytest.fixture
def lane_client(webapp_client, monkeypatch, tmp_path):
    """The webapp with one live Copilot PTY ``s1``, a chief lane in the registry."""
    treat_testclient_as_pc(monkeypatch)
    client, app, overrides = webapp_client
    managed = tmp_path / "chief-managed.json"
    managed.write_text(json.dumps({"s1": {"repo": "repo-a", "number": 7}}), encoding="utf-8")
    app.state.webapp_config = dataclasses.replace(app.state.webapp_config, chief_managed_file=str(managed))
    session = overrides["session"]
    session.list_sessions.return_value = [{
        "session_id": "s1", "kind": "pty", "agent": "copilot", "alive": True, "label": "",
        "project_dir": "work/repo-a", "name": "repo-a", "flags": "--model m1",
        "manual_title": "repo-a#7 Fix it",
    }]
    return client, session


def _steer(client, action):
    return client.post("/api/board/sessions/s1/steer", json={"action": action})


def test_pause_sends_the_server_text_once_and_is_remembered(lane_client):
    client, session = lane_client
    session.send_input.return_value = {"submit_state": "confirmed", "reason": "ok"}
    resp = _steer(client, "pause")
    assert resp.status_code == 200 and resp.json()["delivery"] == "delivered"
    assert session.send_input.call_args.args[1:4] == ("s1", PAUSE, True)
    assert lane_steer.read_pauses()["s1"]["delivery"] == "delivered"
    session.send_input.side_effect = SessionHostError("session exited", status=409)
    assert _steer(client, "pause").json()["delivery"] == "failed"
    assert session.send_input.call_count == 2
    assert lane_steer.read_pauses()["s1"]["reason"] == "session exited"


def test_continue_clears_the_pause_unless_it_failed(lane_client):
    client, session = lane_client
    lane_steer.record_pause("s1", lane_steer.DELIVERED)
    session.send_input.return_value = {"submit_state": "not_submitted"}
    assert _steer(client, "continue").json()["delivery"] == "failed"
    assert "s1" in lane_steer.read_pauses()
    session.send_input.return_value = {"submit_state": "pending", "reason": "deferred"}
    assert _steer(client, "continue").json()["delivery"] == "pending"
    assert lane_steer.read_pauses() == {}


def test_steer_refuses_the_chief_and_an_unknown_action(lane_client):
    client, session = lane_client
    assert _steer(client, "explode").status_code == 400
    session.list_sessions.return_value = [{**session.list_sessions.return_value[0], "label": "chief"}]
    assert _steer(client, "pause").status_code == 409
    session.send_input.assert_not_called()


@pytest.fixture
def restart_env(lane_client, monkeypatch, tmp_path):
    """Restart with the conversation on disk, the spawn and the lane marks recorded."""
    client, session = lane_client
    store = tmp_path / "copilot-state"
    (store / CONVERSATION).mkdir(parents=True)
    (store / CONVERSATION / "events.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(transcript_locate, "_COPILOT_STATE_DIR", store)
    monkeypatch.setattr(restart_router, "live_conversation", lambda *_a: CONVERSATION)
    monkeypatch.setattr(restart_router.launcher, "close_mirror_window", lambda _sid: False)
    monkeypatch.setattr(restart_router, "open_local_terminal_window", lambda *_a: None)
    monkeypatch.setattr(restart_router, "RESTART_STOP_WAIT_S", 0.05)
    monkeypatch.setattr(restart_router, "RESTART_KILL_WAIT_S", 0.05)
    monkeypatch.setattr(restart_router, "RESTART_STOP_POLL_S", 0.01)
    session.get_session.return_value = {"alive": False}
    session.send_input.return_value = {"submit_state": "confirmed", "delivered": True}
    spawned: List[Dict[str, Any]] = []

    def fake_spawn(project_dir, name, flags, port, kind, agent, rows, cols, history_lines=None, label=""):
        spawned.append({"project_dir": project_dir, "flags": flags,
                        "stopped_before": [c.args[1:] for c in session.stop.call_args_list]})
        return {"session_id": "s2", "kind": "pty", "name": name}

    monkeypatch.setattr(restart_router, "spawn_claude_session", fake_spawn)
    carried: List[Any] = []

    async def fake_carry(_cfg, old, new, mark, project_dir):
        carried.append((old, new, mark, str(project_dir).replace("\\", "/")))

    monkeypatch.setattr(board_lane, "_carry_lane_marks", fake_carry)
    return client, session, spawned, carried


def test_restart_resumes_the_lane_conversation_and_types_the_note(restart_env):
    client, session, spawned, carried = restart_env
    lane_steer.record_pause("s1", lane_steer.DELIVERED)
    resp = client.post("/api/board/sessions/s1/restart", json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["stopped"] is True and resp.json()["session_id"] == "s2"
    assert spawned[0]["stopped_before"] == [("s1", "quit")]
    assert spawned[0]["flags"] == f"--resume {CONVERSATION} --model m1"
    assert session.send_input.call_args.args[1:4] == ("s2", lane_steer.RESTART_TEXT, True)
    assert session.rename.call_args.args[1:] == ("s2", "repo-a#7 Fix it")
    assert carried == [("s1", "s2", {"repo": "repo-a", "number": 7}, "work/repo-a")]
    assert lane_steer.read_pauses() == {}


def test_restart_refuses_a_session_that_is_not_a_lane_and_stops_nothing(restart_env):
    client, session, spawned, _carried = restart_env
    session.list_sessions.return_value = [{**session.list_sessions.return_value[0], "session_id": "s9"}]
    resp = client.post("/api/board/sessions/s9/restart", json={})
    assert resp.status_code == 409
    assert resp.json()["detail"] == "Only a chief lane can be restarted"
    session.stop.assert_not_called()
    assert spawned == []


def test_a_failed_start_says_the_old_session_was_stopped(restart_env, monkeypatch):
    client, session, _spawned, carried = restart_env

    def broken_spawn(*_a, **_kw):
        raise RuntimeError("no copilot on PATH")

    monkeypatch.setattr(restart_router, "spawn_claude_session", broken_spawn)
    resp = client.post("/api/board/sessions/s1/restart", json={})
    assert resp.status_code == 502
    assert resp.json()["detail"].startswith("The session was stopped but did not restart (no copilot on PATH)")
    assert carried == []


def test_a_lane_that_will_not_stop_starts_nothing(restart_env):
    client, session, spawned, _carried = restart_env
    session.get_session.return_value = {"alive": True}
    resp = client.post("/api/board/sessions/s1/restart", json={})
    assert resp.status_code == 502
    assert resp.json()["detail"] == "The session did not stop, so no new session was started"
    assert [c.args[2] for c in session.stop.call_args_list] == ["quit", "kill"]
    assert spawned == []
