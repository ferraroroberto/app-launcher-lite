"""Web push delivery rules and the Board events the watch turns into pushes."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.webapp.web_push_watch import Watch
from src import instance_role, notifications, web_push
from src.web_push import crypto

NOON = datetime(2026, 1, 5, 12, 0)
MIDNIGHT = datetime(2026, 1, 5, 23, 45)


@pytest.fixture(autouse=True)
def _canonical(monkeypatch):
    monkeypatch.setattr(instance_role, "canonical_instance", lambda: (True, "canonical"))


def _subscription(name: str = "abc"):
    raw = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": f"https://push.example.test/send/{name}",
            "keys": {"p256dh": crypto.b64url(raw), "auth": crypto.b64url(b"0123456789abcdef")}}


class _Wire:
    """A transport that records each send and answers with one status."""

    def __init__(self, status: int = 201):
        self.status = status
        self.sent = []

    def __call__(self, endpoint, headers, body):
        self.sent.append(endpoint)
        return self.status


def test_an_event_is_sent_once_to_a_device_with_the_kind_on():
    sub = _subscription()
    web_push.subscribe(sub)
    wire = _Wire()
    assert web_push.notify(web_push.KIND_NEEDS_YOU, "s1", "t", "b", local_now=NOON, transport=wire) == 1
    assert web_push.notify(web_push.KIND_NEEDS_YOU, "s1", "t", "b", local_now=NOON, transport=wire) == 0
    assert wire.sent == [sub["endpoint"]]


def test_a_kind_switched_off_sends_nothing():
    sub = _subscription()
    web_push.subscribe(sub)
    wire = _Wire()
    # Lane merged is off by default.
    assert web_push.notify(web_push.KIND_LANE_MERGED, "r1", "t", "b", local_now=NOON, transport=wire) == 0
    assert wire.sent == []


def test_quiet_hours_hold_a_push_until_they_end():
    web_push.subscribe(_subscription())
    wire = _Wire()
    assert web_push.notify(web_push.KIND_NEEDS_YOU, "s1", "t", "b", local_now=MIDNIGHT, transport=wire) == 0
    assert wire.sent == []
    assert web_push.flush_held(local_now=MIDNIGHT, transport=wire) == 0
    assert web_push.flush_held(local_now=NOON, transport=wire) == 1


def test_an_urgent_kind_rings_through_quiet_hours_and_the_others_are_held():
    sub = _subscription()
    web_push.subscribe(sub)
    web_push.update_prefs(sub["endpoint"], {"urgent": [web_push.KIND_CHIEF_QUESTION]})
    wire = _Wire()
    assert web_push.notify(web_push.KIND_CHIEF_QUESTION, "q1", "t", "b", local_now=MIDNIGHT, transport=wire) == 1
    assert web_push.notify(web_push.KIND_NEEDS_YOU, "s1", "t", "b", local_now=MIDNIGHT, transport=wire) == 0
    assert wire.sent == [sub["endpoint"]]


def test_a_subscription_the_service_reports_gone_is_dropped():
    sub = _subscription()
    web_push.subscribe(sub)
    web_push.notify(web_push.KIND_NEEDS_YOU, "s1", "t", "b", local_now=NOON, transport=_Wire(410))
    assert web_push.device_view(sub["endpoint"]) is None


def test_a_non_canonical_instance_sends_nothing(monkeypatch):
    monkeypatch.setattr(instance_role, "canonical_instance", lambda: (False, "linked-worktree"))
    web_push.subscribe(_subscription())
    wire = _Wire()
    assert web_push.notify(web_push.KIND_NEEDS_YOU, "s1", "t", "b", local_now=NOON, transport=wire) == 0
    assert wire.sent == []


def test_the_watch_pushes_a_session_that_newly_needs_you_but_not_on_its_first_beat():
    watch = Watch()
    card = {"session_id": "s1", "status": "awaiting-input", "name": "build", "summary": {"needs": "a decision"}}
    assert watch.your_turn_events([card]) == []
    assert watch.your_turn_events([card]) == []
    fresh = watch.your_turn_events([card, {**card, "session_id": "s2", "name": "docs"}])
    assert [(sid, body) for sid, _, body in fresh] == [("s2", "docs: a decision")]


def test_the_watch_pushes_an_unanswered_question_and_a_newly_merged_row():
    watch = Watch()
    plan = {"state": "ok", "answered": [], "waiting_on_roberto": [{"id": "q1", "ref": "#7", "question": "ship it?"}],  # term-name-exempt: the plan format's own field name
            "queue": [{"repo": "app", "ref": "#7", "status": "merged", "title": "done"}]}
    first = watch.plan_events(plan)
    assert [(kind, key) for kind, key, _, _ in first] == [(web_push.KIND_CHIEF_QUESTION, "q1")]
    plan["queue"].append({"repo": "app", "ref": "#8", "status": "merged", "title": "next"})
    second = watch.plan_events(plan)
    assert (web_push.KIND_LANE_MERGED, "app#8") in [(kind, key) for kind, key, _, _ in second]


def test_a_failed_job_run_reaches_the_devices_with_job_failed_on(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(web_push, "notify", lambda *args, **kwargs: seen.append(args))
    job = SimpleNamespace(id="nightly", name="Nightly sync")
    wording = SimpleNamespace(verdict="failed", detail="run=r1 exit=2")
    notifications._push_to_devices(job, tmp_path / "r1", wording)
    assert seen == [(web_push.KIND_FAILED, "job:nightly:r1", "Board: Nightly sync failed", "run=r1 exit=2", "/?board=other")]
