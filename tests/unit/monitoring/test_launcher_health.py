"""The facts behind the header's health light: what is amber, red, unknown and good.

A fact that could not be read is never good. Rings come from the doorbell's own log
lines, so the wording here is the wording ``app/webapp/chief_doorbell.py`` writes.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from src.monitoring import heal_incidents, launcher_health
from src.monitoring.listeners_sampler import Reading
from src.supervisor import DOWN, OK, UNKNOWN, Probe

_NOW = datetime(2026, 1, 15, 12, 0, 0).astimezone()
_ON = SimpleNamespace(session_host_port=1, chief_doorbell=True, chief_fallback_minutes=0)
_OFF = SimpleNamespace(session_host_port=1, chief_doorbell=False, chief_fallback_minutes=0)
_RANG = "🔔 chief doorbell rang, submit confirmed (idle=True) reason=None"
_LOST = "⚠️ chief doorbell ring not delivered: submit_state=deferred delivered=False reason=None (idle=True) why=[no turn]"
_SKIP = "🔕 chief doorbell skip: mailbox empty (idle=None)"


@pytest.fixture
def box(tmp_path, monkeypatch):
    incidents = tmp_path / "heal-incidents.json"
    monkeypatch.setattr(heal_incidents, "INCIDENTS_FILE", incidents)

    def log(*lines, name="chief-doorbell.log"):
        text = "".join(f"{_NOW - timedelta(minutes=m):%Y-%m-%d %H:%M:%S},000 [INFO] {line}\n" for m, line in lines)
        (tmp_path / name).write_text(text, encoding="utf-8")

    def restarted(at):
        incidents.write_text(json.dumps({"incidents": [{"at": at, "cause": "PC busy", "outcome": "Came back in 9 s"}]}),
                             encoding="utf-8")

    def read(cfg=_ON, host=OK):
        return launcher_health.read(cfg, probe=lambda _port: Probe(host, "said so"), log_dir=tmp_path, now=_NOW)

    log((90, _LOST), (30, _RANG), (5, _SKIP))
    return SimpleNamespace(log=log, restarted=restarted, read=read, incidents=incidents, dir=tmp_path)


def test_all_read_and_fine_is_ok_and_a_failure_over_an_hour_old_is_forgotten(box):
    box.restarted((_NOW - timedelta(minutes=61)).isoformat())
    facts = box.read()
    assert facts["level"] == "ok"
    assert facts["restart"]["state"] == "old"
    assert facts["doorbell"] == {"state": "ok", "failed": 0, "rings": 1}


def test_a_forced_restart_this_hour_is_amber_with_its_cause(box):
    box.restarted((_NOW - timedelta(minutes=59)).isoformat())
    facts = box.read()
    assert facts["level"] == "attention"
    assert facts["restart"]["state"] == "recent"
    assert facts["restart"]["cause"] == "PC busy"


def test_an_undelivered_ring_this_hour_is_amber_even_once_the_bell_is_off(box):
    box.log((50, _LOST), (40, _RANG))
    for cfg in (_ON, _OFF):
        facts = box.read(cfg)
        assert facts["level"] == "attention"
        assert (facts["doorbell"]["failed"], facts["doorbell"]["rings"]) == (1, 2)
        assert facts["doorbell"]["last_why"] == "no turn"
        assert datetime.fromisoformat(facts["doorbell"]["last_failed_at"]) == _NOW - timedelta(minutes=50)


def test_a_session_host_down_is_red_over_everything_else(box):
    box.log((5, _LOST))
    assert box.read(host=DOWN)["level"] == "danger"


def test_what_could_not_be_read_is_unknown_never_ok(box):
    assert box.read(host=UNKNOWN)["level"] == "unknown"

    box.incidents.write_text("{not json", encoding="utf-8")
    assert box.read()["restart"] == {"state": "unknown"}
    assert box.read()["level"] == "unknown"
    box.restarted("no time")
    assert box.read()["level"] == "unknown"
    box.incidents.unlink()
    assert box.read()["restart"] == {"state": "none"}

    (box.dir / "chief-doorbell.log").unlink()
    assert box.read()["level"] == "unknown"
    # Off with no log is a bell that never rang, not a failed read.
    assert box.read(_OFF)["doorbell"] == {"state": "off"}
    assert box.read(_OFF)["level"] == "ok"

    warming = Reading(None, "warming", "no scan has finished yet", None)
    assert launcher_health.payload(warming) == {"level": "unknown", "why": "warming"}


def test_a_log_that_rolled_or_outgrew_the_read_inside_the_hour(box, monkeypatch):
    box.log((5, _SKIP))
    box.log((70, _SKIP), (20, _LOST), name="chief-doorbell.log.1")
    assert box.read()["doorbell"]["failed"] == 1

    # Only part of the hour fits the read: no failure seen is not "none happened".
    monkeypatch.setattr(launcher_health, "LOG_TAIL_BYTES", 200)
    box.log(*((m, _SKIP) for m in range(50, 0, -1)))
    assert box.read()["doorbell"]["state"] == "unknown"


def test_the_load_route_carries_the_facts_without_reading_them(webapp_client, monkeypatch):
    client, _app, _ = webapp_client

    def forbidden(*_a, **_k):
        raise AssertionError("the route must not read the facts on request")

    monkeypatch.setattr(launcher_health, "read", forbidden)
    # Never the live hub.
    monkeypatch.setattr("src.monitoring.lane_load.machine", lambda base_url: {"state": "unknown"})
    body = client.get("/api/system/load").json()
    assert body["launcher"]["level"] == "unknown"
    assert body["cpu"] == {"state": "unknown"} and "cpu_percent" not in body
