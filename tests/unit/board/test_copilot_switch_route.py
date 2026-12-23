"""``POST /api/claude-code/sessions/{sid}/model`` and ``GET .../context``: the
screen comes from the session-host's VT mirror and the switch is confirmed by
the session's own ``events.jsonl``. The route refuses what it can, stores a job
and replies; the job's worker types the switch (the tests run it themselves,
as the Board answer tests do). Nothing here opens a socket: the screen read
and the PTY are replaced by recorders."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

from tests._pc_trust import treat_testclient_as_pc
from tests.unit.sessions.test_copilot_session import (
    IDLE,
    NARROW,
    PORTRAIT,
    TYPED,
    WORKING,
    session_start,
    usage_record,
)


def _live(kind: str = "pty", agent: str = "copilot") -> Dict[str, Any]:
    return {"session_id": "s1", "kind": kind, "agent": agent, "alive": True,
            "rows": 40, "cols": 60, "project_dir": "E:/stubfolder/proj"}


def _event(kind: str, **data: Any) -> str:
    return json.dumps({"type": kind, "data": data}) + "\n"


@pytest.fixture
def copilot_client(webapp_client, monkeypatch, tmp_path):
    """One live Copilot PTY on ``gpt-6-luna`` whose screen is
    ``state["screen"]``; a typed ``/model <id>`` lands in its event log
    while ``state["applies"]``."""
    from app.webapp.routers.sessions import session_screen as router
    from src.session_view.conversation import copilot_figures, copilot_session

    treat_testclient_as_pc(monkeypatch)
    client, _, overrides = webapp_client
    session = overrides["session"]
    session.list_sessions.return_value = [_live()]
    typed: List[Any] = []
    copilot_figures.reset()
    router._CONTEXT_SEEN.clear()
    monkeypatch.setattr(router, "_KEY_GAP_S", 0)
    # The test client ends each request's loop with the request, which would
    # cancel the worker wherever it got to: the test runs it, in _switch.
    _HELD.clear()
    monkeypatch.setattr(router, "_start_model_switch", lambda *args: _HELD.append(args))
    state_session = session
    monkeypatch.setattr(router, "_MODEL_CONFIRM_S", 0.4)
    monkeypatch.setattr(router, "_MODEL_POLL_S", 0.02)
    log = tmp_path / "events.jsonl"
    log.write_text(_event("session.start", selectedModel="gpt-6-luna"), encoding="utf-8")
    state: Dict[str, Any] = {"screen": IDLE, "applies": True, "log": log, "session": state_session}
    monkeypatch.setattr(copilot_session, "event_log", lambda sess, fresh=False: state["log"])

    async def fake_screen(port, sid, rows, cols):
        return state["screen"]

    async def fake_pty(port, sid, keys):
        typed.append(keys)
        command = keys[0][0]
        if state["applies"] and command.startswith("/model "):
            with log.open("a", encoding="utf-8") as fh:
                fh.write(_event("session.model_change", newModel=command.split()[1]))

    monkeypatch.setattr(router, "read_vt_screen", fake_screen)
    monkeypatch.setattr(router, "_type_into_pty", fake_pty)
    return client, typed, state


_HELD: List[Any] = []
_KEY = "switch-key-0001"


def _post(client, model: Any = "mai-code-2-flash", key: Any = _KEY):
    return client.post("/api/claude-code/sessions/s1/model", json={"model": model, "key": key})


def _run_held() -> None:
    from app.webapp.routers.sessions import session_screen as router

    for args in list(_HELD):
        asyncio.run(router._run_model_switch(*args))
    _HELD.clear()


def _switch(client, model: Any = "mai-code-2-flash") -> Dict[str, Any]:
    """Post a switch, run the worker it started, and say how its job ended."""
    from src.board.cards import answer_jobs

    r = _post(client, model)
    assert r.status_code == 200, r.text
    assert r.json()["job"]["state"] == "received"
    _run_held()
    job = answer_jobs.get(_KEY)
    outcome = {"done": "switched"}.get(job["state"], job["state"])
    return {"outcome": outcome, "model": job["label"], "detail": job["reason"] or None}


def test_a_copilot_switch_is_confirmed_by_its_event_log(copilot_client):
    client, typed, _ = copilot_client
    assert _switch(client) == {"outcome": "switched", "model": "mai-code-2-flash", "detail": None}
    assert typed == [[("/model mai-code-2-flash", True)]]


def test_the_reply_comes_before_anything_is_typed(copilot_client):
    from src.board.cards import answer_jobs

    client, typed, _ = copilot_client
    body = _post(client).json()
    assert body["ok"] is True
    assert (body["job"]["key"], body["job"]["state"], body["job"]["label"]) == (
        _KEY, "received", "mai-code-2-flash")
    assert "payload" not in body["job"] and typed == []
    assert answer_jobs.model_switches()["s1"]["state"] == "received"
    _run_held()
    assert typed == [[("/model mai-code-2-flash", True)]]
    assert "s1" not in answer_jobs.model_switches()  # landed: the session's own model is the proof


def test_the_model_already_running_types_nothing(copilot_client):
    client, typed, _ = copilot_client
    assert _switch(client, "gpt-6-luna")["outcome"] == "switched"
    assert typed == []


def test_a_switch_the_log_never_records_is_not_confirmed(copilot_client):
    client, _, state = copilot_client
    state["applies"] = False
    body = _switch(client)
    assert body["outcome"] == "unconfirmed" and "didn't report" in body["detail"]


def test_a_switch_that_never_reached_the_terminal_failed(copilot_client, monkeypatch):
    from app.webapp.routers.sessions import session_screen as router

    client, typed, _ = copilot_client

    async def broken(port, sid, keys):
        raise router._PartialAnswer(0, 1, "terminal socket failed: refused")

    monkeypatch.setattr(router, "_type_into_pty", broken)
    body = _switch(client)
    assert body["outcome"] == "failed" and "nothing reached the terminal" in body["detail"]
    assert typed == []


def test_a_switch_typed_in_part_is_not_confirmed_never_failed(copilot_client, monkeypatch):
    from app.webapp.routers.sessions import session_screen as router

    client, _, _ = copilot_client

    async def partial(port, sid, keys):
        raise router._PartialAnswer(1, 2, "terminal socket failed: reset")

    monkeypatch.setattr(router, "_type_into_pty", partial)
    body = _switch(client)
    assert body["outcome"] == "unconfirmed" and "partly sent" in body["detail"]


def test_a_repeated_key_types_nothing_more(copilot_client):
    client, typed, _ = copilot_client
    assert _switch(client)["outcome"] == "switched"
    again = _post(client)
    assert again.status_code == 200 and again.json()["job"]["state"] == "done"
    _run_held()
    assert typed == [[("/model mai-code-2-flash", True)]]


def test_a_session_already_switching_refuses_another_pick(copilot_client):
    client, typed, _ = copilot_client
    assert _post(client).status_code == 200
    other = _post(client, "gpt-5.6-terra", key="switch-key-0002")
    assert other.status_code == 409 and "Already switching to mai-code-2-flash" in other.json()["detail"]
    _run_held()
    assert typed == [[("/model mai-code-2-flash", True)]]


def test_a_missing_or_bad_key_is_refused_before_anything_is_stored(copilot_client):
    from src.board.cards import answer_jobs

    client, typed, _ = copilot_client
    for key in (None, "short", "has spaces in it!"):
        assert _post(client, key=key).status_code == 400
    assert _HELD == [] and typed == [] and answer_jobs.raw_jobs() == []


@pytest.mark.parametrize("screen,why", [
    (WORKING, "working"), (TYPED, "holds text"), (None, "can't see"),
])
def test_nothing_is_typed_unless_copilot_sits_at_an_empty_prompt(copilot_client, screen, why):
    client, typed, state = copilot_client
    state["screen"] = screen
    r = _post(client)
    assert r.status_code == 409 and why in r.json()["detail"]
    assert typed == [] and _HELD == []


def test_no_event_log_means_nothing_is_typed(copilot_client):
    client, typed, state = copilot_client
    state["log"] = None
    r = _post(client)
    assert r.status_code == 409 and "first prompt" in r.json()["detail"]
    assert typed == [] and _HELD == []


def test_a_model_off_the_copilot_list_is_refused(copilot_client):
    client, typed, _ = copilot_client
    assert _post(client, "opus").status_code == 400
    assert typed == [] and _HELD == []


@pytest.mark.parametrize("screen,body", [
    (IDLE, {"available": True, "percent": 3, "reason": None}),
    (NARROW, {"available": True, "percent": None, "reason": "not_showing"}),
    (None, {"available": False, "percent": None, "reason": "no_screen"}),
])
def test_the_context_ring_reads_copilots_status_line(copilot_client, screen, body):
    client, _, state = copilot_client
    state["screen"] = screen
    got = client.get("/api/claude-code/sessions/s1/context").json()
    assert {k: got[k] for k in body} == body


def test_the_context_route_carries_the_footers_ai_credits(copilot_client):
    from src.session_view.conversation import copilot_figures
    client, _, state = copilot_client
    footer = IDLE[-3].replace("/ commands", "/ commands   Session: 5.62 AIC used")
    state["screen"] = IDLE[:-3] + [footer, "", ""]
    got = client.get("/api/claude-code/sessions/s1/context").json()
    assert (got["percent"], got["ai_credits"]) == (3, 5.62)
    # The footer without the figure, and a narrow terminal, carry none.
    for screen in (IDLE, NARROW):
        copilot_figures.reset()
        state["screen"] = screen
        assert client.get("/api/claude-code/sessions/s1/context").json()["ai_credits"] is None


def test_a_screen_without_the_figures_keeps_the_ring_the_session_had(copilot_client):
    """A repaint caught mid-draw reads no footer: the ring and the credits it
    showed a moment ago stay, and only a session that is gone clears them."""
    from src.session_view.conversation import copilot_figures
    client, _, state = copilot_client
    footer = IDLE[-3].replace("/ commands", "/ commands   Session: 5.62 AIC used")
    state["screen"] = IDLE[:-3] + [footer, "", ""]
    assert client.get("/api/claude-code/sessions/s1/context").json()["percent"] == 3
    state["screen"] = NARROW
    got = client.get("/api/claude-code/sessions/s1/context").json()
    assert (got["available"], got["percent"], got["ai_credits"]) == (True, 3, 5.62)
    copilot_figures.reset()
    assert client.get("/api/claude-code/sessions/s1/context").json()["percent"] is None


def _compaction(at: datetime) -> str:
    return json.dumps({"type": "session.compaction_complete", "data": {"success": True},
                       "timestamp": at.isoformat()}) + "\n"


def test_a_compaction_drops_the_percent_read_before_it(copilot_client):
    client, _, state = copilot_client
    url = "/api/claude-code/sessions/s1/context"
    assert client.get(url).json()["percent"] == 3
    state["screen"] = NARROW
    with state["log"].open("a", encoding="utf-8") as fh:
        fh.write(_compaction(datetime.now(timezone.utc) - timedelta(hours=1)))
    assert client.get(url).json()["percent"] == 3, "a compaction before the read changes nothing"
    with state["log"].open("a", encoding="utf-8") as fh:
        fh.write(_compaction(datetime.now(timezone.utc) + timedelta(seconds=1)))
    got = client.get(url).json()
    assert (got["percent"], got["reason"]) == (None, "compacted")


def test_a_portrait_terminal_still_shows_the_context_and_credits(copilot_client):
    """At 51 columns the footer's percent is cut off: the ring falls back to the
    estimate from the session's own last prompt, flagged as one, and a wide
    footer's own figure wins again once it shows."""
    client, _, state = copilot_client
    state["log"].write_text(session_start("own") + usage_record("own", 40849, 572478000, "2026-12-19T10:05:00Z"),
                            encoding="utf-8")
    state["screen"] = PORTRAIT
    got = client.get("/api/claude-code/sessions/s1/context").json()
    assert (got["percent"], got["percent_estimated"], got["percent_stale"], got["ai_credits"], got["reason"]) \
        == (4, True, False, 0.57, None)
    state["screen"] = IDLE
    got = client.get("/api/claude-code/sessions/s1/context").json()
    assert (got["percent"], got["percent_estimated"], got["ai_credits"]) == (3, False, 0.57)


def test_an_unrecognised_footer_turns_stale_and_logs_what_was_seen(copilot_client, monkeypatch, caplog):
    client, _, state = copilot_client
    real, later = time.monotonic, [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: real() + later[0])
    url = "/api/claude-code/sessions/s1/context"
    assert client.get(url).json()["percent"] == 3
    state["screen"] = IDLE[:-3] + [" ← sidebar  context 9 percent full", ""]
    later[0] = 600.0
    with caplog.at_level(logging.INFO):
        got = [client.get(url).json() for _ in range(2)][-1]
    # The percent is the session's last one, marked stale; the credits are unknown.
    assert (got["percent"], got["percent_stale"], got["ai_credits"]) == (3, True, None)
    seen = [r.getMessage() for r in caplog.records if "context 9 percent full" in r.getMessage()]
    assert len(seen) == 1 and "context" in seen[0]


def test_attached_sessions_name_copilots_logged_model(copilot_client):
    from src.board.live.sessions import attach_transcript_model
    _, _, state = copilot_client
    with state["log"].open("a", encoding="utf-8") as fh:
        fh.write(_event("session.model_change", newModel="gpt-5.6-sol"))
    out = attach_transcript_model([_live()])
    assert out[0]["transcript_model"] == "gpt-5.6-sol"


def test_the_switch_route_is_passkey_gated():
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/claude-code/sessions/abc/model") == "passkey"


@pytest.mark.parametrize("live,status,detail", [
    (_live(agent="other"), 409, "can't switch model"),
    (_live(kind="remote"), 409, "detached"),
])
def test_a_switch_that_cannot_be_driven_types_nothing(copilot_client, live, status, detail):
    client, typed, state = copilot_client
    state["session"].list_sessions.return_value = [live]
    r = _post(client)
    assert r.status_code == status and detail in r.json()["detail"]
    assert typed == []


def test_a_gone_session_and_an_unreachable_host_are_told_apart(copilot_client):
    from src.clients.session import SessionHostError

    client, typed, state = copilot_client
    state["session"].list_sessions.return_value = []
    assert _post(client).status_code == 409
    state["session"].list_sessions.side_effect = SessionHostError("timed out")
    assert _post(client).status_code == 503
    assert typed == []


def test_the_switch_is_audited_without_the_conversation(copilot_client, monkeypatch):
    from src import audit

    client, _, _ = copilot_client
    logged: List[Any] = []
    monkeypatch.setattr(audit, "session_log", lambda sid, event, **kw: logged.append((sid, event, kw)))
    _switch(client)
    assert logged == [("s1", "model_switch", {"agent": "copilot", "model": "mai-code-2-flash",
                                              "reason": "switched"})]
