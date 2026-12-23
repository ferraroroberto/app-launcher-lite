"""Clearing a PC load alert: it goes, a new one shows, and nothing unread is ever OK."""
from __future__ import annotations

import pytest

from app.webapp.routers import misc
from src.clients import hub_health as hh
from src.monitoring.pc_alerts import AlertGone, ClearedAlerts

_NOW = 1_800_000_000.0


def _event(ts: float, level: str = "act") -> dict:
    """A local-llm-hub event: one finding per event, with its time."""
    return {"level": level, "kind": "system", "metric": "tcpip_4231", "value": 4231, "ts": ts,
            "reason": "Windows logged TCP ran out of ephemeral ports", "fix": "Find the burst"}


def _lite_events(count: int, age: str) -> dict:
    """A local-llm-hub-lite event finding: one per protocol, the time only as an age."""
    return {"level": "act", "kind": "system", "metric": "tcp_exhaustion", "value": count,
            "reason": f"TCP ran out of ephemeral ports {age}", "fix": None}


def _percent(level: str = "act") -> dict:
    return {"level": level, "kind": "system", "metric": "commit_percent", "value": 93.0,
            "reason": "Memory commit 93%", "fix": "Reboot"}


_PROBE = {"level": "unknown", "kind": "probe", "metric": "disk", "reason": "The disk probe failed", "fix": None}


def _reading(*findings: dict, at: float = _NOW) -> dict:
    rank = {"ok": 0, "unknown": 1, "watch": 2, "act": 3}
    verdict = max((f["level"] for f in findings), key=rank.__getitem__, default="ok")
    reason = findings[0]["reason"] if findings else "No pressure found"
    return hh.parse({"verdict": verdict, "reason": reason, "findings": list(findings), "sampled_at": at})


def _clear_all(cleared: ClearedAlerts, reading: dict) -> None:
    for alert in cleared.view(reading)["alerts"]:
        cleared.clear(reading, alert["id"])


def _verdict(cleared: ClearedAlerts, reading: dict) -> str:
    cleared.observe(reading)
    return cleared.view(reading)["verdict"]


def test_a_cleared_alert_leaves_and_the_verdict_drops_to_what_remains():
    cleared, reading = ClearedAlerts(), _reading(_event(_NOW - 60), _percent("watch"))
    before = cleared.view(reading)
    assert (before["verdict"], len(before["alerts"])) == ("act", 2)
    cleared.clear(reading, before["alerts"][0]["id"])
    after = cleared.view(reading)
    assert (after["verdict"], after["reason"], after["fix"]) == ("watch", "Memory commit 93%", "Reboot")
    assert [a["reason"] for a in after["alerts"]] == ["Memory commit 93%"]
    assert after["still_over"] == []


@pytest.mark.parametrize("seen, later, new", [
    (_reading(_event(_NOW - 60)), _reading(_event(_NOW - 60), at=_NOW + 900), False),
    (_reading(_event(_NOW - 60)), _reading(_event(_NOW + 5), _event(_NOW - 60), at=_NOW + 30), True),
    # The same event ages, and older ones leave the count.
    (_reading(_lite_events(2, "3 min ago (2 events in the last hour)")),
     _reading(_lite_events(1, "13 min ago"), at=_NOW + 630), False),
    # A second event shows by the count, or by its time when an old one left the count.
    (_reading(_lite_events(1, "just now")),
     _reading(_lite_events(2, "just now (2 events in the last hour)"), at=_NOW + 30), True),
    (_reading(_lite_events(1, "50 min ago")), _reading(_lite_events(1, "just now"), at=_NOW + 900), True),
    (_reading(_percent("watch")), _reading(_percent("watch")), False),
    (_reading(_percent("watch")), _reading(_percent("act")), True),
])
def test_only_a_new_event_or_a_worse_level_shows_again(seen, later, new):
    cleared = ClearedAlerts()
    _clear_all(cleared, seen)
    assert _verdict(cleared, later) == (later["verdict"] if new else "ok")


def test_a_live_condition_is_named_while_over_and_shows_on_its_next_crossing():
    cleared, over = ClearedAlerts(), _reading(_percent())
    _clear_all(cleared, over)
    assert cleared.view(over)["still_over"] == ["Memory commit 93%"]
    assert cleared.watching()  # the hub is read until it ends, page open or not
    assert _verdict(cleared, _reading()) == "ok"
    assert not cleared.watching()
    assert _verdict(cleared, over) == "act"


def test_what_could_not_be_read_is_never_ok_and_drops_no_clear():
    cleared, partly = ClearedAlerts(), _reading(_percent(), _PROBE)
    _clear_all(cleared, partly)
    got = cleared.view(partly)
    assert (got["verdict"], got["why"], got["reason"]) == ("unknown", "hub", "The disk probe failed")
    unread = hh._unknown("unreachable", "down")
    assert _verdict(cleared, unread) == "unknown"
    assert _verdict(cleared, _reading(_percent())) == "ok"  # still the crossing that was cleared
    # A verdict no finding explains keeps its level.
    odd = {**_reading(_percent("watch")), "verdict": "act"}
    assert cleared.view(odd)["verdict"] == "act"


def test_a_clear_survives_a_restart_and_a_damaged_file_shows_the_alert(tmp_path):
    path, reading = tmp_path / "cleared.json", _reading(_event(_NOW - 60))
    _clear_all(ClearedAlerts(path), reading)
    assert _verdict(ClearedAlerts(path), reading) == "ok"
    path.write_text("{", encoding="utf-8")
    assert _verdict(ClearedAlerts(path), reading) == "act"


def test_a_long_sentence_from_the_hub_is_cut_to_a_row():
    long = {**_event(_NOW - 60), "reason": "TCP ran out of ephemeral ports; " + "holder " * 200}
    assert len(ClearedAlerts().view(_reading(long))["alerts"][0]["reason"]) == 240


def test_an_alert_not_in_the_reading_cannot_be_cleared():
    with pytest.raises(AlertGone):
        ClearedAlerts().clear(_reading(), "commit_percent")
    with pytest.raises(AlertGone):
        ClearedAlerts().clear(None, "commit_percent")


def test_the_route_clears_one_alert_and_the_sampler_keeps_watching_it(webapp_client, monkeypatch):
    client, app, _ = webapp_client
    app.state.webapp_config.llm_hub_url = "http://hub.test"
    monkeypatch.setattr(hh, "fetch", lambda url: _reading(_percent()))
    sampler = misc.hub_health_sampler(app)
    sampler.executor = type("Inline", (), {"submit": staticmethod(lambda fn, *a: fn(*a))})()
    now = [1000.0]
    sampler.clock = lambda: now[0]
    client.get("/api/system/health")
    sampler.maybe_scan()
    alert = client.get("/api/system/health").json()["alerts"][0]
    assert client.post("/api/system/health/clear", json={}).status_code == 400
    assert client.post("/api/system/health/clear", json={"id": "gone"}).status_code == 409
    body = client.post("/api/system/health/clear", json={"id": alert["id"]}).json()
    assert (body["verdict"], body["alerts"], body["still_over"]) == ("ok", [], ["Memory commit 93%"])
    now[0] += 10 * sampler.demand_s
    assert sampler.maybe_scan() is True  # nobody asked, but a live clear is held
