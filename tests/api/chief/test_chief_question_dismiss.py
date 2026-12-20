"""POST /api/board/questions/{id}/dismiss and /restore: Remove question, no chief turn.

The routes load this checkout's own ``copilot/skills/_lib/chief_plan_dismiss.py`` by
path over a plan file under ``tmp_path``, so no test can reach the real chief-plan.json.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.clients import session as session_client
from tests._pc_trust import treat_testclient_as_pc

_COPILOT = Path(__file__).resolve().parents[3] / "copilot"
_VERSION = "2026-12-20T10:00:00Z"
_PLAN = {
    "version": 1, "updated_at": _VERSION, "lanes": [], "queue": [],
    "waiting_on_owner": [{"id": "q1", "text": "Keep it?", "question": "Keep it?"},
                         {"id": "q2", "text": "Merge it?", "question": "Merge it?"}],
}


@pytest.fixture
def questions(webapp_client, tmp_path, monkeypatch):
    """(client, plan file) over the real writer; typing into any session fails the test."""
    treat_testclient_as_pc(monkeypatch)
    monkeypatch.setattr(session_client, "send_input", lambda *a, **k: pytest.fail("the chief was messaged"))
    client, app, _ = webapp_client
    cfg = app.state.webapp_config
    cfg.fleet_config_dir = str(_COPILOT)
    plan = tmp_path / "chief-plan.json"
    plan.write_text(json.dumps(_PLAN), encoding="utf-8")
    cfg.chief_plan_file = str(plan)
    return client, plan


def _ids(plan: Path) -> list:
    return [w["id"] for w in json.loads(plan.read_text(encoding="utf-8"))["waiting_on_owner"]]


def test_routes_are_passkey_gated(webapp_client):
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/board/questions/q1/dismiss") == "passkey"
    client, _, _ = webapp_client
    assert client.post("/api/board/questions/q1/dismiss", json={"updated_at": _VERSION}).status_code == 403


def test_remove_then_undo(questions):
    client, plan = questions
    resp = client.post("/api/board/questions/q1/dismiss", json={"updated_at": _VERSION})
    assert resp.status_code == 200
    body = resp.json()
    assert body["removed"] == "q1"
    assert [w["id"] for w in body["plan"]["waiting_on_owner"]] == ["q2"]
    assert _ids(plan) == ["q2"]
    journal = plan.with_name("chief-journal.jsonl").read_text(encoding="utf-8")
    assert '"kind": "dismissed"' in journal
    resp = client.post("/api/board/questions/q1/restore")
    assert resp.status_code == 200 and resp.json()["restored"] == "q1"
    assert _ids(plan) == ["q1", "q2"]
    assert client.post("/api/board/questions/q1/restore").status_code == 404


@pytest.mark.parametrize(("item", "updated_at", "status"), [
    ("q1", "2026-12-19T09:00:00Z", 409),  # the plan changed: a re-asked question stays
    ("q9", _VERSION, 404),
    ("Bad.Id", _VERSION, 400),
    ("q1", "", 400),
])
def test_refusals_leave_the_plan(questions, item, updated_at, status):
    client, plan = questions
    resp = client.post(f"/api/board/questions/{item}/dismiss", json={"updated_at": updated_at})
    assert resp.status_code == status
    assert _ids(plan) == ["q1", "q2"]


def test_copilot_folder_without_the_writer_is_503(questions, tmp_path):
    client, plan = questions
    client.app.state.webapp_config.fleet_config_dir = str(tmp_path / "empty")
    resp = client.post("/api/board/questions/q1/dismiss", json={"updated_at": _VERSION})
    assert resp.status_code == 503 and "Copilot folder" in resp.json()["detail"]
    assert _ids(plan) == ["q1", "q2"]
