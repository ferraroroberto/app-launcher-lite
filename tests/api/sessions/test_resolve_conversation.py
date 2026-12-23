"""The ``#resume/<id>`` deep link's routes: resolving a Copilot conversation id
to its project and live session, and a resume launch that never starts a
second session on a conversation already open."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from app.webapp.routers.sessions import conversation_link as link_router
from src.session_view.conversation import conversation_link
from src.session_view.reading import transcript_locate
from tests._pc_trust import treat_testclient_as_pc

CONVERSATION = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-2222-3333-4444-555555555555"


def write_conversation(store: Path, cid: str, cwd: Path, turn: bool = True) -> Path:
    folder = store / cid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "workspace.yaml").write_text(
        f"id: {cid}\ncwd: {cwd}\ncreated_at: 2026-12-01T10:00:00.000Z\n", encoding="utf-8")
    line = {"type": "user.message", "data": {"content": "Fix the login bug"}} if turn else {"type": "session.start"}
    (folder / "events.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    return folder


@pytest.fixture
def setup(webapp_client, monkeypatch, tmp_path):
    client, _, overrides = webapp_client
    treat_testclient_as_pc(monkeypatch)
    project = overrides["tmp_projects_dir"] / "live-proj"
    project.mkdir()
    store = tmp_path / "copilot-state"
    monkeypatch.setattr(transcript_locate, "_COPILOT_STATE_DIR", store)
    write_conversation(store, CONVERSATION, project)
    monkeypatch.setattr(link_router, "live_conversation", lambda *_a: "")
    monkeypatch.setattr(conversation_link, "holder_starts", lambda _folder: {})

    spawned: list = []
    from app.webapp.routers.machine import apps as apps_router

    def fake_spawn(project_dir, name, flags, port, kind="pty", agent="copilot",
                   rows=40, cols=120, history_lines=None):
        spawned.append(flags)
        return {"session_id": "new-sid", "kind": kind, "agent": agent}

    monkeypatch.setattr(apps_router, "spawn_claude_session", fake_spawn)
    monkeypatch.setattr(apps_router, "open_local_terminal_window", lambda *_a: None)
    return client, overrides["session"], project, spawned, store


def _live(project: Path, sid: str = "live-sid", flags: str = "", started: float = 0.0) -> dict:
    return {
        "session_id": sid, "agent": "copilot", "kind": "pty", "alive": True,
        "project_dir": str(project), "started_at": started or time.time() - 5, "flags": flags,
    }


def _launch(client, cid: str = CONVERSATION):
    return client.post("/api/apps/live-proj/launch", json={
        "agent": "copilot", "resume_id": cid, "ignore_behind": True, "in_page": True,
    })


def test_a_past_conversation_resolves_to_its_project(setup):
    client = setup[0]
    resp = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["app_id"] == "live-proj" and body["live_sid"] is None
    assert body["resumable"] is True and body["busy"] is False
    assert set(body["timing_ms"]) == {"located", "total"}


def test_an_upper_case_id_and_a_project_hint_resolve_the_same(setup):
    client = setup[0]
    resp = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION.upper()}?project=live-proj")
    assert resp.status_code == 200 and resp.json()["app_id"] == "live-proj"


def test_a_session_launched_on_it_is_named_and_not_resumable(setup):
    client, session, project, _, _ = setup
    session.list_sessions.return_value = [_live(project, flags=f"--resume {CONVERSATION} --autopilot")]
    body = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").json()
    assert body["live_sid"] == "live-sid" and body["session"]["session_id"] == "live-sid"
    assert body["resumable"] is False


def test_a_session_whose_log_is_the_conversation_is_named(setup, monkeypatch):
    client, session, project, _, _ = setup
    session.list_sessions.return_value = [_live(project, "other-sid"), _live(project, "mine")]
    monkeypatch.setattr(link_router, "live_conversation",
                        lambda _live, _rows, s: CONVERSATION if s["session_id"] == "mine" else OTHER)
    assert client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").json()["live_sid"] == "mine"


def test_a_live_session_in_another_folder_or_conversation_is_not_it(setup, tmp_path):
    client, session, project, _, _ = setup
    session.list_sessions.return_value = [
        _live(project, flags=f"--resume {OTHER}"),
        _live(tmp_path / "elsewhere", "far", flags=f"--resume {CONVERSATION}"),
    ]
    body = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").json()
    assert body["live_sid"] is None and body["resumable"] is True


def test_an_unknown_id_is_404_and_a_malformed_one_400(setup):
    client = setup[0]
    resp = client.get(f"/api/claude-code/resolve-conversation/{OTHER}")
    assert resp.status_code == 404 and OTHER in resp.json()["detail"]
    assert client.get("/api/claude-code/resolve-conversation/not-an-id").status_code == 400


def test_a_conversation_nobody_typed_in_is_not_resumable(setup, tmp_path):
    client, _, project, _, store = setup
    write_conversation(store, OTHER, project, turn=False)
    assert client.get(f"/api/claude-code/resolve-conversation/{OTHER}").json()["resumable"] is False
    assert _launch(client, OTHER).status_code == 409


def test_a_folder_that_is_no_coding_project_has_no_app(setup, tmp_path):
    client, _, _, _, store = setup
    write_conversation(store, OTHER, tmp_path / "elsewhere")
    body = client.get(f"/api/claude-code/resolve-conversation/{OTHER}").json()
    assert body["app_id"] is None and body["resumable"] is False


def test_an_unreadable_session_list_is_503_not_a_launch(setup):
    client, session, _, spawned, _ = setup
    session.list_sessions.side_effect = session.SessionHostError("down")
    assert client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").status_code == 503
    assert _launch(client).status_code == 503 and spawned == []


def test_the_route_is_refused_off_the_tailnet(webapp_client):
    client = webapp_client[0]
    assert client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").status_code == 403


def test_a_resume_launch_of_a_live_conversation_is_409(setup):
    client, session, project, spawned, _ = setup
    session.list_sessions.return_value = [_live(project, flags=f"--resume {CONVERSATION}")]
    resp = _launch(client)
    assert resp.status_code == 409 and "already open" in resp.json()["detail"]
    assert spawned == []


def test_a_resume_launch_with_no_live_session_spawns_it(setup):
    client, _, _, spawned, _ = setup
    resp = _launch(client)
    assert resp.status_code == 200, resp.text
    assert spawned and spawned[0].startswith(f"--resume {CONVERSATION} ")


def test_a_resume_launch_refuses_another_project_and_a_bad_id(setup, webapp_client):
    client, _, _, spawned, _ = setup
    (webapp_client[2]["tmp_projects_dir"] / "other-proj").mkdir()
    resp = client.post("/api/apps/other-proj/launch", json={"agent": "copilot", "resume_id": CONVERSATION,
                                                             "ignore_behind": True})
    assert resp.status_code == 409 and "another folder" in resp.json()["detail"]
    assert _launch(client, "../etc").status_code == 400
    assert _launch(client, OTHER).status_code == 409
    assert spawned == []


def test_a_conversation_held_by_an_unpairable_process_is_busy(setup, monkeypatch):
    client, session, project, spawned, _ = setup
    now = time.time()
    monkeypatch.setattr(conversation_link, "holder_starts", lambda _folder: {4242: now})
    # Two sessions launched together, neither naming its conversation.
    session.list_sessions.return_value = [_live(project, sid, started=now) for sid in ("a", "b")]
    body = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").json()
    assert body["live_sid"] is None and body["busy"] is True and body["resumable"] is False
    resp = _launch(client)
    assert resp.status_code == 409 and "already running" in resp.json()["detail"]
    assert spawned == []


def test_a_holding_process_pairs_with_the_session_started_with_it(setup, monkeypatch):
    client, session, project, _, _ = setup
    now = time.time()
    monkeypatch.setattr(conversation_link, "holder_starts", lambda _folder: {4242: now + 2})
    session.list_sessions.return_value = [_live(project, "mine", started=now),
                                          _live(project, "older", started=now - 3600)]
    assert client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").json()["live_sid"] == "mine"
