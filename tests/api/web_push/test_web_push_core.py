"""Web push delivery rules and the Board events the watch turns into pushes."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.webapp.web_push_watch import Watch
from src import instance_role, notifications, safe_outbound, web_push
from src.chief.planning.plan import read_chief_plan
from src.web_push import crypto
from src.webapp_config import WebappConfig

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


def _write_plan(path, *merged):
    """A plan file as the chief writes it: one question, ``merged`` finished rows."""
    path.write_text(json.dumps({
        "version": 1, "lanes": [], "queue": [],
        "waiting_on_owner": [{"id": "q1", "ref": "#7", "question": "ship it?"}],
        "history": [{"repo": "app", "ref": ref, "status": "merged", "title": "done"} for ref in merged],
    }), encoding="utf-8")


def test_the_watch_pushes_an_unanswered_question_and_a_newly_merged_row(tmp_path):
    watch = Watch()
    plan_file = tmp_path / "chief-plan.json"
    _write_plan(plan_file, "#7")
    first = watch.plan_events(read_chief_plan(plan_file))
    assert [(kind, key) for kind, key, _, _ in first] == [(web_push.KIND_CHIEF_QUESTION, "q1")]
    _write_plan(plan_file, "#7", "#8")
    second = watch.plan_events(read_chief_plan(plan_file))
    assert (web_push.KIND_LANE_MERGED, "app#8") in [(kind, key) for kind, key, _, _ in second]


async def test_a_beat_pushes_the_chiefs_question_from_the_configured_plan_file(monkeypatch, tmp_path):
    from app.webapp import web_push_watch

    sent = []
    monkeypatch.setattr(web_push, "subscribers_for", lambda kind: kind == web_push.KIND_CHIEF_QUESTION)
    monkeypatch.setattr(web_push, "flush_held", lambda: 0)
    monkeypatch.setattr(web_push, "notify", lambda *args, **kwargs: sent.append(args))
    plan_file = tmp_path / "chief-plan.json"
    _write_plan(plan_file)
    await web_push_watch.tick_once(WebappConfig(chief_plan_file=str(plan_file)), Watch())
    assert sent == [(web_push.KIND_CHIEF_QUESTION, "q1", "Board: the chief asks", "#7: ship it?", "/?board=chief")]


async def test_a_beat_pushes_a_session_that_newly_lands_in_your_turn(monkeypatch, tmp_path):
    """Only the session-host read is faked, so the watch's real join runs."""
    from app.webapp import web_push_watch

    sent = []
    live = []
    monkeypatch.setattr(web_push, "subscribers_for", lambda kind: kind == web_push.KIND_NEEDS_YOU)
    monkeypatch.setattr(web_push, "flush_held", lambda: 0)
    monkeypatch.setattr(web_push, "notify", lambda *args, **kwargs: sent.append(args))
    monkeypatch.setattr(web_push_watch, "read_live_sessions", lambda port: (list(live), None))
    # A lane stopped on a question: Copilot's event log is what puts it in Your turn.
    events = tmp_path / "events.jsonl"
    asking = {"type": "tool.execution_start", "data": {"toolCallId": "c1", "toolName": "ask_user"}}
    events.write_text(json.dumps(asking), encoding="utf-8")
    stopped = {
        "status": "needs-you", "launcher_session_id": "s1", "transcript_path": str(events),
        "updated_at": datetime.now().astimezone().isoformat(),
    }
    state_file = tmp_path / "sessions.json"
    state_file.write_text(json.dumps({"t1": stopped}), encoding="utf-8")
    cfg = WebappConfig(sessions_state_file=str(state_file))
    watch = Watch()
    await web_push_watch.tick_once(cfg, watch)  # baseline
    live.append({"session_id": "s1", "name": "build", "kind": "pty", "alive": True})
    await web_push_watch.tick_once(cfg, watch)
    assert [(kind, title, url) for kind, _, title, _, url in sent] == [
        (web_push.KIND_NEEDS_YOU, "Board: your session needs you", "/?board=s1"),
    ]


async def _your_turn_beats(monkeypatch, tmp_path, session, row):
    """Baseline beat with no session, then two with it; the pushes sent. Only
    the session-host read is faked, so the watch's real join runs."""
    from app.webapp import web_push_watch

    sent = []
    live = []
    monkeypatch.setattr(web_push, "subscribers_for", lambda kind: kind == web_push.KIND_NEEDS_YOU)
    monkeypatch.setattr(web_push, "flush_held", lambda: 0)
    monkeypatch.setattr(web_push, "notify", lambda *args, **kwargs: sent.append(args))
    monkeypatch.setattr(web_push_watch, "read_live_sessions", lambda port: (list(live), None))
    state_file = tmp_path / "sessions.json"
    state_file.write_text(json.dumps({"t1": row}), encoding="utf-8")
    cfg = WebappConfig(sessions_state_file=str(state_file))
    watch = Watch()
    await web_push_watch.tick_once(cfg, watch)  # baseline
    live.append(session)
    await web_push_watch.tick_once(cfg, watch)
    await web_push_watch.tick_once(cfg, watch)
    return [(title, body, url) for _, _, title, body, url in sent]


async def test_a_finished_session_in_a_repo_with_an_open_issue_pushes_once(monkeypatch, tmp_path):
    now = datetime.now().astimezone().isoformat()
    events = tmp_path / "events.jsonl"
    events.write_text(json.dumps({"type": "assistant.turn_end", "data": {}}), encoding="utf-8")
    row = {"status": "needs-you", "launcher_session_id": "s1", "transcript_path": str(events), "updated_at": now}
    claim = {"repo": "app", "number": 7, "branch": "fix/7", "started_at": now}
    (tmp_path / "active-issues.json").write_text(json.dumps({"app#7": claim}), encoding="utf-8")
    session = {"session_id": "s1", "name": "build", "kind": "pty", "alive": True, "project_dir": "E:/x/app"}
    sent = await _your_turn_beats(monkeypatch, tmp_path, session, row)
    assert sent == [("Board: your session needs you", "build: awaiting input", "/?board=s1")]


async def test_a_chief_with_an_overdue_unread_mailbox_pushes_once(monkeypatch, tmp_path):
    from app.webapp import chief_doorbell

    monkeypatch.setattr(chief_doorbell, "unread_mailbox_age", lambda cfg: 900.0)
    row = {"status": "idle", "launcher_session_id": "s1", "updated_at": datetime.now().astimezone().isoformat()}
    session = {"session_id": "s1", "name": "chief", "kind": "pty", "label": "chief", "alive": True}
    sent = await _your_turn_beats(monkeypatch, tmp_path, session, row)
    assert sent == [("Board: your session needs you", "chief: mailbox unread", "/?board=s1")]


def test_a_chiefs_unread_mailbox_is_not_pushed_again_when_its_status_changes():
    watch = Watch()
    watch.your_turn_events([])
    card = {"session_id": "s1", "status": "idle", "name": "chief", "mailbox_unread_seconds": 900}
    assert len(watch.your_turn_events([card])) == 1
    assert watch.your_turn_events([{**card, "status": "working", "mailbox_unread_seconds": 930}]) == []


def _ci(stamp, **projects):
    """A forge snapshot's ``ci`` block: each project is ``(state, pipeline_id)``."""
    return {"fetched_at": stamp, "projects": {
        f"grp/{name}": {"repo": name, "state": state, "pipeline_id": pid}
        for name, (state, pid) in projects.items()
    }}


def test_the_watch_pushes_a_pipeline_turning_red_once_and_not_one_red_at_start():
    watch = Watch()
    assert watch.ci_events(_ci(None)) == []  # nothing read yet: no baseline either
    assert watch.ci_events(_ci("t1", api=("red", 10), web=("green", None))) == []  # already red at start
    assert watch.ci_events(_ci("t1", api=("red", 10), web=("red", 11))) == []  # same read: not compared twice
    fresh = watch.ci_events(_ci("t2", api=("red", 10), web=("red", 11)))
    assert [(key, body) for key, _, body in fresh] == [("pipeline:11", "web: pipeline failed")]
    assert watch.ci_events(_ci("t3", api=("red", 10), web=("red", 11))) == []  # once per pipeline
    again = watch.ci_events(_ci("t4", api=("red", 12), web=("red", 11)))
    assert [key for key, _, _ in again] == ["pipeline:12"]


def test_an_unreadable_project_is_not_red_and_a_recovered_read_does_not_repeat():
    watch = Watch()
    watch.ci_events(_ci("t1", api=("green", None)))
    assert watch.ci_events(_ci("t2", api=("unknown", None))) == []
    assert [k for k, _, _ in watch.ci_events(_ci("t3", api=("red", 5)))] == ["pipeline:5"]
    assert watch.ci_events(_ci("t4", api=("unknown", None))) == []
    assert watch.ci_events(_ci("t5", api=("red", 5))) == []


def test_the_pipeline_key_sends_once_to_devices_with_job_failed_on_and_honours_the_switch():
    on, off = _subscription("on"), _subscription("off")
    web_push.subscribe(on)
    web_push.subscribe(off)
    web_push.update_prefs(off["endpoint"], {"kinds": {web_push.KIND_FAILED: False}})
    wire = _Wire()
    args = (web_push.KIND_FAILED, "pipeline:11", "Board: pipeline failed", "web: pipeline failed", "/?board=other")
    assert web_push.notify(*args, local_now=NOON, transport=wire) == 1
    assert web_push.notify(*args, local_now=NOON, transport=wire) == 0
    assert wire.sent == [on["endpoint"]]
    assert web_push.notify(web_push.KIND_FAILED, "pipeline:12", "t", "b", local_now=MIDNIGHT, transport=wire) == 0  # held


def test_a_failed_job_run_reaches_the_devices_with_job_failed_on(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(web_push, "notify", lambda *args, **kwargs: seen.append(args))
    job = SimpleNamespace(id="nightly", name="Nightly sync")
    wording = SimpleNamespace(verdict="failed", detail="run=r1 exit=2")
    notifications._push_to_devices(job, tmp_path / "r1", wording)
    assert seen == [(web_push.KIND_FAILED, "job:nightly:r1", "Board: Nightly sync failed", "run=r1 exit=2", "/?board=other")]


async def test_a_beat_reads_the_forge_snapshot_only_while_a_device_has_job_failed_on(monkeypatch):
    from app.webapp import web_push_watch
    from src.clients import gitlab

    sent = []
    wanted = {web_push.KIND_FAILED: False}
    monkeypatch.setattr(web_push, "subscribers_for", lambda kind: wanted.get(kind, False))
    monkeypatch.setattr(web_push, "flush_held", lambda: 0)
    monkeypatch.setattr(web_push, "notify", lambda *args, **kwargs: sent.append(args))
    snapshots = iter([_ci("t1", api=("green", None)), _ci("t2", api=("red", 7)), _ci("t3", api=("red", 7))])
    monkeypatch.setattr(gitlab, "snapshot", lambda: {"ci": next(snapshots)})
    watch = Watch()
    cfg = SimpleNamespace(chief_plan_file="none.json")
    await web_push_watch.tick_once(cfg, watch)  # no device on: the snapshot is not read
    wanted[web_push.KIND_FAILED] = True
    await web_push_watch.tick_once(cfg, watch)  # baseline
    await web_push_watch.tick_once(cfg, watch)
    await web_push_watch.tick_once(cfg, watch)
    assert sent == [(web_push.KIND_FAILED, "pipeline:7", "Board: pipeline failed", "api: pipeline failed", "/?board=other")]


def test_every_kind_has_its_own_push_open_usage_id():
    """The page counts a notification open by kind; a kind it does not name
    would be counted without one."""
    source = (Path(__file__).resolve().parents[3] / "app/webapp/static/push/push-open.js").read_text(encoding="utf-8")
    named = dict(re.findall(r"case '(\w+)': usage\.track\('push\.open\.(\w+)'\)", source))
    assert named == {kind: kind for kind in web_push.KIND_DEFAULTS}


# conftest swaps `_post` out for every test; this is the real delivery function.
_REAL_POST = web_push._post


@pytest.mark.parametrize(
    ("endpoint", "reason"),
    [
        ("https://127.0.0.1/push/abc", "loopback_address"),
        ("https://169.254.169.254/latest/meta-data/", "metadata_address"),
        ("https://192.168.1.20/push/abc", "private_address"),
    ],
)
def test_delivery_refuses_an_endpoint_that_is_not_a_public_address(endpoint, reason):
    with pytest.raises(safe_outbound.OutboundRefused) as refused:
        _REAL_POST(endpoint, {}, b"")
    assert refused.value.reason == reason


def test_delivery_returns_the_status_the_push_service_answered(monkeypatch):
    seen = {}

    def _fetch(url, **kwargs):
        seen.update(url=url, **kwargs)
        return safe_outbound.Response(status=410, headers={}, body=b"", url=url)

    monkeypatch.setattr(safe_outbound, "fetch", _fetch)
    assert _REAL_POST("https://push.example/send/abc", {"TTL": "60"}, b"sealed") == 410
    assert seen["method"] == "POST" and seen["body"] == b"sealed"
    assert seen["headers"] == {"TTL": "60"}
    assert not seen.get("allow_loopback")
