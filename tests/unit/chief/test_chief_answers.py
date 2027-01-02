"""The Board's answered marks on the chief's questions, shared by every device.

``POST /api/board/answers`` claims the questions a send answers,
``GET /api/board/chief-plan`` returns them, and a second send of one is
refused. These tests drive two devices against one webapp while the chief
rewrites its plan, and pin that the app never writes the plan file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.chief.planning import answers as chief_answers
from tests._pc_trust import treat_testclient_as_pc


def _write_plan(path: Path, updated_at: str, waiting: list | None = None) -> str:
    text = json.dumps({
        "version": 1, "updated_at": updated_at, "lanes": [],
        "queue": [{"repo": "app-launcher", "ref": "#1487", "title": "marks", "status": "building"}],
        "waiting_on_owner": [
            {"id": "q-plans", "text": "Approve the plans?", "asked_ts": "2026-10-10T08:00:00Z"},
            {"text": "Remember the last tab?"},
        ] if waiting is None else waiting,
    })
    path.write_text(text, encoding="utf-8")
    return text


def _send(client, key: str, version: str, ids: list):
    return client.post("/api/board/answers", json={"owner": [], "chief": {
        "key": key, "head": "Answers from the Board", "owner_heading": "", "owner_lines": [], "also": "",
        "plan_updated_at": version, "answered_ids": ids,
    }})


@pytest.fixture
def _bypass_gate(monkeypatch):
    """Treat the TestClient host as loopback so the route logic runs (the
    passkey gate itself is pinned by test_answered_route_is_passkey_gated)."""
    treat_testclient_as_pc(monkeypatch)


def test_answered_route_is_passkey_gated(webapp_client):
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/board/chief/answered") == "passkey"
    client, _, _ = webapp_client
    resp = client.post("/api/board/chief/answered", json={"updated_at": "", "ids": ["0"]})
    assert resp.status_code == 403
    assert not chief_answers.CHIEF_ANSWERED_FILE.exists()


def test_two_devices_share_the_marks_while_the_chief_rewrites_its_plan(webapp_client, _bypass_gate):
    client_a, app, _ = webapp_client
    client_b = TestClient(app)
    plan_file = Path(app.state.webapp_config.chief_plan_file)
    plan_text = _write_plan(plan_file, "2026-10-10T09:00:00Z")

    assert client_b.get("/api/board/chief-plan").json()["answered"] == []
    resp = client_a.post("/api/board/chief/answered", json={
        "updated_at": "2026-10-10T09:00:00Z", "ids": ["q-plans", "1"],
    })
    assert resp.json() == {
        "recorded": True, "updated_at": "2026-10-10T09:00:00Z", "answered": ["q-plans", "1"],
    }
    assert client_b.get("/api/board/chief-plan").json()["answered"] == ["q-plans", "1"]
    # The plan file is the chief's: recording marks never touched it.
    assert plan_file.read_text(encoding="utf-8") == plan_text

    # An unrelated rewrite: the id stays answered; a bare position names nothing.
    _write_plan(plan_file, "2026-10-10T09:05:00Z")
    for client in (client_a, client_b):
        assert client.get("/api/board/chief-plan").json()["answered"] == ["q-plans"]
    # A page still on the old plan can't mark a position on the new one.
    resp = client_a.post("/api/board/chief/answered", json={
        "updated_at": "2026-10-10T09:00:00Z", "ids": ["1"],
    })
    assert resp.json() == {
        "recorded": False, "updated_at": "2026-10-10T09:05:00Z", "answered": ["q-plans"],
    }


def test_a_second_answer_is_refused_and_a_re_asked_question_is_open(
    webapp_client, _bypass_gate, monkeypatch
):
    from app.webapp.routers.board import board_owner
    from src.board.cards import answer_jobs

    started: list = []
    monkeypatch.setattr(board_owner, "_run_in_background", lambda _app, keys: started.extend(keys))
    client, app, _ = webapp_client
    plan_file = Path(app.state.webapp_config.chief_plan_file)
    _write_plan(plan_file, "2026-10-10T09:00:00Z")

    assert _send(client, "send-first-1", "2026-10-10T09:00:00Z", ["q-plans"]).status_code == 200
    # The page's own resend of that request is the same answer, not a second one.
    assert _send(client, "send-first-1", "2026-10-10T09:00:00Z", ["q-plans"]).status_code == 200

    # Another device, its sheet as old or newer, after the chief rewrote the plan.
    _write_plan(plan_file, "2026-10-10T09:05:00Z")
    for key, version in (("send-stale-1", "2026-10-10T09:00:00Z"), ("send-fresh-1", "2026-10-10T09:05:00Z")):
        resp = _send(client, key, version, ["q-plans"])
        assert resp.status_code == 409
        assert resp.json()["already_answered"] == ["q-plans"]
    assert [j["key"] for j in answer_jobs.snapshot()] == ["send-first-1"]
    assert started == ["send-first-1", "send-first-1"]

    # The chief removes it: a sheet still showing it sends nothing.
    _write_plan(plan_file, "2026-10-10T09:10:00Z", [])
    assert _send(client, "send-gone-01", "2026-10-10T09:00:00Z", ["q-plans"]).status_code == 409
    # Asked again under the same id and words, it is open and takes one answer.
    _write_plan(plan_file, "2026-10-10T09:15:00Z", [
        {"id": "q-plans", "text": "Approve the plans?", "asked_ts": "2026-10-10T09:15:00Z"},
    ])
    assert client.get("/api/board/chief-plan").json()["answered"] == []
    assert _send(client, "send-again-1", "2026-10-10T09:15:00Z", ["q-plans"]).status_code == 200
    assert client.get("/api/board/chief-plan").json()["answered"] == ["q-plans"]


def _plan(version: str, **item) -> dict:
    return {"state": "ok", "updated_at": version, "waiting_on_owner": [{"id": "q1", "question": "Go?", **item}]}


def test_a_send_that_failed_releases_its_marks(tmp_path: Path):
    path = tmp_path / "answered.json"
    plan = _plan("v1")
    assert chief_answers.claim(plan, ["q1"], "v1", "job-one-01", path) == (["q1"], [])
    chief_answers.release("job-two-01", path)
    assert chief_answers.read_answered(plan, path) == ["q1"]
    chief_answers.release("job-one-01", path)
    assert chief_answers.read_answered(plan, path) == []


def test_an_old_sheet_never_marks_a_question_asked_after_it(tmp_path: Path):
    path = tmp_path / "answered.json"
    plan = _plan("2026-10-10T09:10:00Z", asked_ts="2026-10-10T09:05:00Z")
    assert chief_answers.claim(plan, ["q1"], "2026-10-10T09:00:00Z", "job-one-01", path) == ([], [])
    assert chief_answers.read_answered(plan, path) == []


def test_no_plan_records_nothing(webapp_client, _bypass_gate):
    client, _, _ = webapp_client
    resp = client.post("/api/board/chief/answered", json={"updated_at": "", "ids": ["0"]})
    assert resp.json() == {"recorded": False, "updated_at": "", "answered": []}
    assert not chief_answers.CHIEF_ANSWERED_FILE.exists()


@pytest.mark.parametrize("body", [
    {"ids": ["0"]},
    {"updated_at": 5, "ids": ["0"]},
    {"updated_at": "x", "ids": "0"},
    {"updated_at": "x", "ids": [0]},
])
def test_malformed_body_is_refused(webapp_client, _bypass_gate, body):
    client, _, _ = webapp_client
    assert client.post("/api/board/chief/answered", json=body).status_code == 400


def test_unreadable_or_foreign_marks_read_as_none(tmp_path: Path):
    path = tmp_path / "answered.json"
    plan = _plan("v1")
    assert chief_answers.read_answered(plan, path) == []
    for text in ("not json", json.dumps({"updated_at": "v1", "ids": ["q1"]}), json.dumps({"marks": {"q1": "x"}})):
        path.write_text(text, encoding="utf-8")
        assert chief_answers.read_answered(plan, path) == []


def test_clean_ids_drops_blanks_and_duplicates_and_caps():
    assert chief_answers.clean_ids([" a ", "", "a", "b"]) == ["a", "b"]
    assert chief_answers.clean_ids(["x" * 500])[0] == "x" * chief_answers.MAX_ID_LEN
    many = [str(i) for i in range(chief_answers.MAX_IDS + 10)]
    assert len(chief_answers.clean_ids(many)) == chief_answers.MAX_IDS
    assert chief_answers.clean_ids(None) is None
    assert chief_answers.clean_ids(["a", 1]) is None
