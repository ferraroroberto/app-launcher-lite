"""POST /api/claude-code/sessions/{sid}/restart: stop the session, then resume the same conversation."""

from __future__ import annotations

import pytest

from app.webapp.routers import board_spawn
from app.webapp.routers import session_restart as restart_router
from src import middleware
from src.session_view import transcript_locate

CONVERSATION = "11111111-2222-3333-4444-555555555555"


def _row(**extra):
    row = {
        "session_id": "old-sid", "kind": "pty", "agent": "copilot", "alive": True,
        "name": "lane work", "label": "lane", "project_dir": "C:/work/repo",
        "flags": '--resume older -i "start the task" --model m1 --autopilot',
        "rows": 30, "cols": 100, "manual_title": "",
    }
    row.update(extra)
    return row


@pytest.fixture
def restart(webapp_client, tmp_path, monkeypatch):
    """The route with its gate open, one live session, its conversation on disk and a recording spawn."""
    client, _, overrides = webapp_client
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS", frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )
    store = tmp_path / "copilot-state"
    (store / CONVERSATION).mkdir(parents=True)
    (store / CONVERSATION / "events.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(transcript_locate, "_COPILOT_STATE_DIR", store)
    monkeypatch.setattr(restart_router, "live_conversation", lambda *_a: CONVERSATION)
    monkeypatch.setattr(restart_router.launcher, "close_mirror_window", lambda _sid: False)
    monkeypatch.setattr(restart_router, "open_local_terminal_window", lambda *_a: None)
    monkeypatch.setattr(restart_router, "RESTART_STOP_WAIT_S", 0.1)
    monkeypatch.setattr(restart_router, "RESTART_STOP_POLL_S", 0.01)
    session = overrides["session"]
    session.list_sessions.return_value = [_row()]
    session.get_session.return_value = {"alive": False}
    spawned: dict = {}

    def fake_spawn(project_dir, name, flags, port, kind, agent, rows, cols, history_lines=None, label=""):
        # The old process must be gone before the new one starts.
        spawned["stopped_before"] = [c.args for c in session.stop.call_args_list]
        spawned.update(project_dir=project_dir, name=name, flags=flags, agent=agent,
                       rows=rows, cols=cols, label=label)
        return {"session_id": "new-sid", "kind": "pty", "name": name}

    monkeypatch.setattr(restart_router, "spawn_claude_session", fake_spawn)
    return client, session, spawned


def _post(client, sid="old-sid"):
    return client.post(f"/api/claude-code/sessions/{sid}/restart", json={})


def test_restart_stops_then_resumes_the_same_conversation(restart):
    client, session, spawned = restart
    resp = _post(client)
    assert resp.status_code == 200
    body = resp.json()
    assert body["session_id"] == "new-sid" and body["resumed"] is True
    assert body["conversation"] == CONVERSATION
    assert spawned["stopped_before"] == [(8466, "old-sid", "quit")]
    # The conversation is pinned; the first prompt and the old resume token are gone; the rest stays.
    assert spawned["flags"] == f"--resume {CONVERSATION} --model m1 --autopilot"
    assert (spawned["name"], spawned["label"], spawned["agent"]) == ("lane work", "lane", "copilot")
    assert str(spawned["project_dir"]).replace("\\", "/") == "C:/work/repo"
    assert (spawned["rows"], spawned["cols"]) == (30, 100)


def test_restart_carries_the_manual_title_to_the_new_session(restart):
    client, session, _ = restart
    session.list_sessions.return_value = [_row(manual_title="my name")]
    assert _post(client).status_code == 200
    assert session.rename.call_args.args == (8466, "new-sid", "my name")


@pytest.mark.parametrize("row, reason", [
    pytest.param(_row(kind="remote"), "detached", id="detached"),
    pytest.param(_row(alive=False), "already ended", id="ended"),
    pytest.param(_row(label="chief"), "chief has its own Restart", id="chief"),
    pytest.param(_row(agent="other"), "cannot resume a conversation", id="no-resume-path"),
])
def test_unsupported_sessions_are_refused_and_left_running(restart, row, reason):
    client, session, spawned = restart
    session.list_sessions.return_value = [row]
    resp = _post(client)
    assert resp.status_code == 409 and reason in resp.json()["detail"]
    session.stop.assert_not_called()
    assert spawned == {}


def test_a_conversation_not_on_disk_is_refused_and_left_running(restart, monkeypatch):
    client, session, spawned = restart
    monkeypatch.setattr(restart_router, "live_conversation", lambda *_a: "99999999-0000-0000-0000-000000000000")
    resp = _post(client)
    assert resp.status_code == 409 and "has no conversation 99999999" in resp.json()["detail"]
    session.stop.assert_not_called()
    assert spawned == {}


def test_a_session_with_no_recorded_conversation_is_refused(restart, monkeypatch):
    client, session, _ = restart
    monkeypatch.setattr(restart_router, "live_conversation", lambda *_a: "")
    resp = _post(client)
    assert resp.status_code == 409 and "no conversation is recorded" in resp.json()["detail"]
    session.stop.assert_not_called()


def test_an_unknown_session_is_a_404(restart):
    client, _, _ = restart
    assert _post(client, "nope").status_code == 404


def test_an_unreadable_session_list_is_not_a_missing_session(restart):
    client, session, _ = restart
    session.list_sessions.side_effect = board_spawn.session_client.SessionHostError("timed out")
    resp = _post(client)
    assert resp.status_code == 503 and "unreachable" in resp.json()["detail"]
    session.stop.assert_not_called()


def test_a_second_restart_of_the_same_session_is_refused(restart):
    client, session, _ = restart
    restart_router._restarting.add("old-sid")
    try:
        resp = _post(client)
    finally:
        restart_router._restarting.discard("old-sid")
    assert resp.status_code == 409 and "already restarting" in resp.json()["detail"]
    session.stop.assert_not_called()


def test_a_spawn_that_fails_after_the_stop_says_the_conversation_is_saved(restart, monkeypatch):
    client, _, _ = restart

    def failing_spawn(*_a, **_k):
        raise restart_router.session_client.SessionHostError("host refused", status=502)

    monkeypatch.setattr(restart_router, "spawn_claude_session", failing_spawn)
    resp = _post(client)
    assert resp.status_code == 502
    assert "stopped but did not restart" in resp.json()["detail"]
    assert "conversation is saved" in resp.json()["detail"]
    assert "old-sid" not in restart_router._restarting


def test_the_route_is_passkey_gated_like_every_route_that_spawns_a_session():
    assert middleware.routes.terminal_guard_level("/api/claude-code/sessions/abc/restart") == "passkey"
