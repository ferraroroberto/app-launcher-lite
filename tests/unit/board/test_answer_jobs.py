"""The answer sheet's jobs: the store, a restart, the message to the chief and
the later look at the chief's log.

The store is :mod:`src.board.cards.answer_jobs` (its file redirected per test by
``tests/conftest.py``); the worker is :mod:`app.webapp.routers.board.board_owner`,
run here on a loop of the test's own with the session-host faked, so no test
reaches GitLab or a PTY. The chief's Copilot event log is a file the test
writes. The owner-check route itself is pinned in ``test_owner_checks.py``.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from app.webapp.routers.board import board_owner
from src.board.cards import answer_jobs, answer_landed

CHIEF = {"session_id": "chief-1", "alive": True, "kind": "pty", "label": "chief"}
HEAD = "Answers from the Board (1 of 1):\n1. q → yes"


def _job(key, kind=answer_jobs.OWNER_CHECK, label="demo#7", payload=None):
    return {"key": key, "kind": kind, "label": label, "payload": payload or {}}


def test_a_key_on_file_is_kept_and_a_retry_runs_only_a_failed_job():
    first = answer_jobs.accept([_job("key-aaaa-1")], now=100.0)
    assert first[0]["state"] == "received"
    answer_jobs.update("key-aaaa-1", answer_jobs.DONE, now=101.0)
    again = answer_jobs.accept([_job("key-aaaa-1", label="other")], now=102.0)
    assert again[0]["state"] == "done" and again[0]["label"] == "demo#7"
    assert answer_jobs.retry("key-aaaa-1")["state"] == "done"
    answer_jobs.update("key-aaaa-1", answer_jobs.FAILED, reason="glab down")
    assert answer_jobs.retry("key-aaaa-1")["state"] == "received"
    assert answer_jobs.retry("no-such-key") is None


def test_a_job_is_claimed_once():
    answer_jobs.accept([_job("key-bbbb-1")])
    assert answer_jobs.claim("key-bbbb-1", "posting")["state"] == "running"
    assert answer_jobs.claim("key-bbbb-1", "posting") is None


def test_a_restart_resumes_waiting_jobs_and_never_reruns_a_cut_off_one():
    answer_jobs.accept([_job("key-cccc-1"), _job("key-cccc-2")])
    answer_jobs.claim("key-cccc-2", "posting")
    assert answer_jobs.recover() == ["key-cccc-1"]
    cut = answer_jobs.get("key-cccc-2")
    assert cut["state"] == "unconfirmed" and "restarted" in cut["reason"]


def test_finished_jobs_leave_the_file_after_a_day_and_unfinished_ones_stay():
    answer_jobs.accept([_job("key-dddd-1"), _job("key-dddd-2")], now=0.0)
    answer_jobs.update("key-dddd-1", answer_jobs.DONE, now=0.0)
    answer_jobs.accept([_job("key-dddd-3")], now=answer_jobs.KEEP_FINISHED_S + 1)
    assert [j["key"] for j in answer_jobs.snapshot()] == ["key-dddd-2", "key-dddd-3"]


def test_a_corrupt_file_reads_as_no_jobs():
    answer_jobs.ANSWER_JOBS_FILE.write_text("{not json", encoding="utf-8")
    assert answer_jobs.snapshot() == []


def test_only_a_not_confirmed_or_failed_row_can_be_dismissed():
    answer_jobs.accept([_job("key-eeee-1"), _job("key-eeee-2"), _job("key-eeee-3")])
    answer_jobs.update("key-eeee-1", answer_jobs.UNCONFIRMED, reason="cut off")
    answer_jobs.update("key-eeee-2", answer_jobs.DONE)
    assert answer_jobs.dismiss("key-eeee-1")["state"] == "unconfirmed"
    assert answer_jobs.dismiss("key-eeee-2")["state"] == "done"
    assert answer_jobs.dismiss("key-eeee-3")["state"] == "received"
    assert [j["key"] for j in answer_jobs.snapshot()] == ["key-eeee-2", "key-eeee-3"]
    assert answer_jobs.dismiss("key-eeee-1") is None


@pytest.fixture
def chief(monkeypatch, tmp_path):
    """A running chief whose terminal answers ``verdict``; returns what it was sent.

    Its Copilot event log is ``state["log"]``, a file the test appends to.
    """
    sent: list = []
    log = tmp_path / "events.jsonl"
    log.write_text(json.dumps({"type": "session.start", "data": {}}) + "\n", encoding="utf-8")
    state = {"verdict": {"submit_state": "confirmed", "reason": "ok"}, "live": [CHIEF], "error": None, "log": log}

    async def live(_cfg):
        return state["live"], {"rows": {}}, state["error"]

    def send(_port, sid, text, submit):
        sent.append((sid, text, submit))
        return state["verdict"]

    async def no_audit(*_a, **_k):
        return None

    monkeypatch.setattr(board_owner, "_live_sessions_with_chief_label", live)
    monkeypatch.setattr(board_owner.session_client, "send_input", send)
    monkeypatch.setattr(board_owner, "audit_off_loop", no_audit)
    monkeypatch.setattr(answer_landed.copilot_session, "event_log", lambda _session, fresh=False: state["log"])
    cfg = SimpleNamespace(session_host_port=1, chief_plan_file=str(tmp_path / "plan.json"),
                          gitlab_group="", gitlab_host="", fleet_config_dir="")
    app = SimpleNamespace(state=SimpleNamespace(webapp_config=cfg))
    return app, state, sent


def _chief_job(key, owner_keys=(), also="", head=HEAD):
    return _job(key, answer_jobs.CHIEF_SEND, "chief", {
        "head": head, "owner_heading": "Owner checks answered on the Board: Validate",
        "owner_lines": [{"key": k, "line": f"[{k}] Validated"} for k in owner_keys],
        "also": also, "plan_updated_at": "", "answered_ids": [],
    })


def test_the_chief_hears_only_the_owner_checks_that_landed(chief):
    app, _state, sent = chief
    answer_jobs.accept([_job("own-ok-01"), _job("own-bad-01"), _chief_job("chief-0001", ["own-ok-01", "own-bad-01"],
                                                                         also="thanks")])
    answer_jobs.update("own-ok-01", answer_jobs.DONE)
    answer_jobs.update("own-bad-01", answer_jobs.FAILED, reason="glab down")
    asyncio.run(board_owner._run_jobs(app, ["chief-0001"]))
    assert sent == [("chief-1", HEAD + "\nOwner checks answered on the Board: Validate\n"
                                      "[own-ok-01] Validated\nAlso: thanks", True)]
    job = answer_jobs.get("chief-0001")
    assert (job["state"], job["detail"]) == ("done", "chief told")


@pytest.mark.parametrize("verdict, live, error, state, why", [
    ({"submit_state": "unconfirmed", "reason": "unverified"}, [CHIEF], None, "unconfirmed", "did not confirm"),
    ({"submit_state": "pending", "reason": "deferred"}, [CHIEF], None, "unconfirmed", "Enter waits"),
    ({}, [], None, "failed", "not running"),
    ({}, [], "timed out", "failed", "unreachable"),
])
def test_a_message_the_chief_did_not_confirm_is_never_done(chief, verdict, live, error, state, why):
    app, fake, _sent = chief
    fake.update(verdict=verdict, live=live, error=error)
    answer_jobs.accept([_chief_job("chief-0002")])
    asyncio.run(board_owner._run_jobs(app, ["chief-0002"]))
    job = answer_jobs.get("chief-0002")
    assert job["state"] == state and why in job["reason"]


def test_a_chief_message_with_nothing_left_to_say_sends_nothing(chief):
    app, _state, sent = chief
    answer_jobs.accept([_job("own-bad-02"), _chief_job("chief-0003", ["own-bad-02"], head="")])
    answer_jobs.update("own-bad-02", answer_jobs.FAILED, reason="glab down")
    asyncio.run(board_owner._run_jobs(app, ["chief-0003"]))
    assert sent == []
    assert answer_jobs.get("chief-0003")["state"] == "done"


def test_the_chief_waits_for_owner_checks_another_request_is_still_applying(chief, monkeypatch):
    app, _state, sent = chief

    chief_is_waiting = threading.Event()

    def slow_apply(_cfg, ans):
        # Applies only once the chief is parked on this key, not after a guessed delay.
        assert chief_is_waiting.wait(10)
        return {"ok": True}

    monkeypatch.setattr(board_owner, "_apply", slow_apply)
    answer_jobs.accept([_job("own-slow-1", payload={"answer": {"ref": "demo#7", "answer": "done"}}),
                        _chief_job("chief-0004", ["own-slow-1"], head="")])

    async def release_when_chief_waits():
        while "own-slow-1" not in board_owner._SETTLED:
            await asyncio.sleep(0)
        chief_is_waiting.set()

    async def both():
        # The chief's task starts first, as a later request's would while an earlier one still applies.
        await asyncio.gather(board_owner._run_jobs(app, ["chief-0004"]), board_owner._run_jobs(app, ["own-slow-1"]),
                             release_when_chief_waits())

    asyncio.run(both())
    assert [text for _sid, text, _submit in sent] == [
        "Owner checks answered on the Board: Validate\n[own-slow-1] Validated"]
    assert board_owner._SETTLED == {}


# ------------------------------------------------- a send confirmed later

def _typed(log, text, **data):
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user.message", "data": {"content": text, **data}}) + "\n")


def _send_unconfirmed(chief, key):
    app, fake, sent = chief
    fake["verdict"] = {"submit_state": "unconfirmed", "reason": "unverified"}
    answer_jobs.accept([_chief_job(key)])
    asyncio.run(board_owner._run_jobs(app, [key]))
    assert answer_jobs.get(key)["state"] == "unconfirmed"
    return fake, sent


def test_an_unconfirmed_send_the_chief_later_shows_turns_done_on_the_next_refresh(chief):
    fake, _sent = _send_unconfirmed(chief, "chief-0005")
    # Nothing in the log yet: still not confirmed.
    assert answer_landed.refresh([CHIEF])[0]["state"] == "unconfirmed"
    # Copilot writes the typed prompt as it was typed; whitespace may differ.
    _typed(fake["log"], HEAD.replace("\n", "\n  "))
    job = answer_landed.refresh([CHIEF])[0]
    assert (job["state"], job["reason"]) == ("done", "")
    assert "log shows" in job["detail"]


def test_a_send_that_never_lands_stays_not_confirmed_says_how_to_check_and_can_be_dismissed(chief):
    fake, _sent = _send_unconfirmed(chief, "chief-0006")
    # An older prompt, one the harness sent itself, and another message are not it.
    _typed(fake["log"], HEAD, source="autopilot")
    _typed(fake["log"], "something else entirely")
    job = answer_landed.refresh([CHIEF])[0]
    assert job["state"] == "unconfirmed"
    assert "open the chief's Chat" in job["reason"] and "nothing is sent again" in job["reason"]
    # An unreadable session list leaves it as it is.
    assert answer_landed.refresh(None)[0]["state"] == "unconfirmed"
    assert answer_jobs.dismiss("chief-0006")["state"] == "unconfirmed"
    assert answer_jobs.snapshot() == []


def test_a_prompt_typed_before_the_send_does_not_confirm_it(chief):
    app, fake, _sent = chief
    # The same text already in the log before this send is an earlier one.
    _typed(fake["log"], HEAD)
    _send_unconfirmed(chief, "chief-0007")
    assert answer_landed.refresh([CHIEF])[0]["state"] == "unconfirmed"


def test_an_unconfirmed_send_is_never_resent_by_itself(chief):
    _fake, sent = _send_unconfirmed(chief, "chief-0008")
    assert len(sent) == 1
    # Neither a Retry, a restart nor a Board refresh types it again.
    assert answer_jobs.retry("chief-0008")["state"] == "unconfirmed"
    assert answer_jobs.recover() == []
    answer_landed.refresh([CHIEF])
    asyncio.run(board_owner._run_jobs(chief[0], ["chief-0008"]))
    assert len(sent) == 1


def _switch_job(key, sid="s1", label="gpt-6-luna"):
    return {"key": key, "label": label, "payload": {"sid": sid, "agent": "copilot", "model": label}}


def test_a_session_has_one_model_switch_under_way_and_a_resubmit_is_the_same_job():
    first = answer_jobs.accept_switch(_switch_job("sw-key-0001"), now=100.0)
    assert first["state"] == "received"
    # The same key again is the job on file, not a second one.
    assert answer_jobs.accept_switch(_switch_job("sw-key-0001", label="other"))["label"] == "gpt-6-luna"
    # Another key for the same session is refused with the switch holding it.
    assert answer_jobs.accept_switch(_switch_job("sw-key-0002"))["key"] == "sw-key-0001"
    # Another session is free, and so is this one once its switch ended.
    assert answer_jobs.accept_switch(_switch_job("sw-key-0003", sid="s2"))["key"] == "sw-key-0003"
    answer_jobs.update("sw-key-0001", answer_jobs.DONE)
    assert answer_jobs.accept_switch(_switch_job("sw-key-0004"))["key"] == "sw-key-0004"


def test_a_model_switch_is_never_on_the_boards_sheet_or_retried_from_it():
    answer_jobs.accept_switch(_switch_job("sw-key-0001"))
    answer_jobs.update("sw-key-0001", answer_jobs.FAILED, reason="nothing reached the terminal")
    assert answer_jobs.snapshot() == []
    assert answer_landed.refresh(None) == []
    assert answer_jobs.retry("sw-key-0001")["state"] == "failed"


def test_the_row_shows_a_switch_under_way_or_unconfirmed_and_never_a_landed_one():
    answer_jobs.accept_switch(_switch_job("sw-key-0001", sid="s1"), now=100.0)
    answer_jobs.accept_switch(_switch_job("sw-key-0002", sid="s2"), now=100.0)
    answer_jobs.update("sw-key-0002", answer_jobs.UNCONFIRMED, reason="no report", now=110.0)
    answer_jobs.accept_switch(_switch_job("sw-key-0003", sid="s3"), now=100.0)
    answer_jobs.update("sw-key-0003", answer_jobs.DONE, now=110.0)
    shown = answer_jobs.model_switches(now=120.0)
    assert {sid: j["state"] for sid, j in shown.items()} == {"s1": "received", "s2": "unconfirmed"}
    assert shown["s2"]["reason"] == "no report" and "payload" not in shown["s2"]
    # An unconfirmed switch is forgotten after a while; one under way is not.
    later = answer_jobs.model_switches(now=110.0 + answer_jobs.SWITCH_SHOWN_S + 1)
    assert list(later) == ["s1"]


def test_a_restart_fails_a_switch_that_never_started_and_leaves_it_off_the_boards_queue():
    answer_jobs.accept_switch(_switch_job("sw-key-0001", sid="s1"))
    answer_jobs.accept_switch(_switch_job("sw-key-0002", sid="s2"))
    answer_jobs.claim("sw-key-0002", "switching")
    answer_jobs.accept([_job("key-eeee-1")])
    assert answer_jobs.recover() == ["key-eeee-1"]
    assert answer_jobs.get("sw-key-0001")["state"] == "failed"
    cut = answer_jobs.get("sw-key-0002")
    assert cut["state"] == "unconfirmed" and "restarted" in cut["reason"]
    # Neither is run again by a later restart.
    assert answer_jobs.recover() == ["key-eeee-1"]


@pytest.mark.parametrize("read", [lambda: answer_jobs.get("key-ffff-1"), answer_jobs.raw_jobs], ids=["get", "raw_jobs"])
def test_a_write_waits_for_a_read_in_progress(monkeypatch, read):
    """Windows refuses to replace a file another handle has open."""
    answer_jobs.accept([_job("key-ffff-1")])
    reading, release, errors = threading.Event(), threading.Event(), []
    real_read = answer_jobs.read_json_or

    def held_read(path, *args, **kwargs):
        if threading.current_thread() is not reader:
            return real_read(path, *args, **kwargs)
        with open(path, encoding="utf-8"):
            reading.set()
            release.wait(10)
        return real_read(path, *args, **kwargs)

    def write():
        try:
            answer_jobs.update("key-ffff-1", answer_jobs.DONE)
        except OSError as exc:
            errors.append(exc)

    monkeypatch.setattr(answer_jobs, "read_json_or", held_read)
    reader, writer = threading.Thread(target=read), threading.Thread(target=write)
    reader.start()
    assert reading.wait(10)
    writer.start()
    writer.join(0.5)
    waited = writer.is_alive()
    release.set()
    reader.join(10)
    writer.join(10)
    assert waited and errors == []
    assert answer_jobs.get("key-ffff-1")["state"] == "done"
