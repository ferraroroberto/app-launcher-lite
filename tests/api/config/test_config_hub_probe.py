"""GET /api/config never waits for the look for the hub, and says it is unknown until it ends."""

from __future__ import annotations

import threading

import pytest

from app.webapp.routers.settings import config as config_routes
from src.clients import hub_endpoint as he

FOUND = he.HubEndpoint("http://hub.test", "detected")


class SlowDetector:
    """A first look that lasts until the test lets it end."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.probes = 0
        self._found = None

    def cached(self):
        return self._found, self._found is not None

    def detect(self):
        self.probes += 1
        assert self.release.wait(10), "the test never let the probe end"
        self._found = FOUND
        return FOUND


@pytest.fixture
def slow_detector(monkeypatch):
    detector = SlowDetector()
    monkeypatch.setattr(he, "DETECTOR", detector)
    monkeypatch.setattr(config_routes, "_hub_probe", None)
    yield detector
    detector.release.set()


def test_the_first_read_answers_unknown_while_one_probe_runs(webapp_client, slow_detector):
    client, _, _ = webapp_client
    for _ in range(2):
        body = client.get("/api/config").json()
        assert body["llm_hub_pending"] is True
        assert body["llm_hub_local"]["source"] == "unknown"
        assert body["llm_hub_local"]["reason"] == he.PENDING.reason

    slow_detector.release.set()
    config_routes._hub_probe.result(timeout=10)

    body = client.get("/api/config").json()
    assert body["llm_hub_pending"] is False
    assert body["llm_hub_local"]["url"] == FOUND.url
    assert slow_detector.probes == 1


def test_app_start_begins_the_probe(webapp_client, slow_detector):
    client, _, _ = webapp_client
    with client:  # runs the app's lifespan; no request is made
        slow_detector.release.set()
        config_routes._hub_probe.result(timeout=10)
    assert slow_detector.probes == 1
