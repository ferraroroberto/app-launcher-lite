"""Finding the local hub through the vendored resolver: a saved address, then the
machine file, then the first well-known one that answers ``/healthz`` as a hub,
else ``unknown`` with the reason. Real loopback listeners stand in for the hubs;
every client of the address reads it through Lite's one binding."""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Iterator, List

import pytest

from src import hub_endpoint as resolver
from src import middleware, notifications
from src.clients import hub_endpoint as he
from src.clients import speech as speech_client
from tests.unit.clients._hub_lookup import open_hub_lookup

HUB = {"ok": True, "service": "local-llm-hub"}
HUB_LITE = {"ok": True, "service": "local-llm-hub-lite"}


@pytest.fixture
def serve() -> Iterator[Callable[..., str]]:
    """``serve(body, status)`` starts a listener answering that at every path."""
    servers: List[ThreadingHTTPServer] = []

    def start(body: object, status: int = 200) -> str:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 — the http.server hook name
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # port-host-exempt: an ephemeral loopback port
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"  # port-host-exempt: the test's own listener

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def closed_port() -> str:
    """An address nothing listens on: bound, never listening, held for the test."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))  # port-host-exempt: an ephemeral loopback port
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"  # port-host-exempt: the test's own socket
    sock.close()


@pytest.fixture
def loopback_client(monkeypatch) -> None:
    """The TestClient host as loopback, so /api/transcribe's passkey gate is skipped."""
    monkeypatch.setattr(middleware.trust, "LOOPBACK_HOSTS", frozenset({"testclient", "127.0.0.1", "::1"}))  # port-host-exempt: the loopback names, no address of a service


@pytest.fixture
def machine_file(monkeypatch, tmp_path):
    return open_hub_lookup(monkeypatch, tmp_path)


@pytest.fixture
def detect_among(monkeypatch, machine_file) -> Callable[..., he.Detector]:
    """Open the lookup (the suite runs with it shut) and detect over the test's own addresses."""

    def use(*candidates: str, **kwargs: object) -> he.Detector:
        detector = he.Detector(candidates, **kwargs)
        monkeypatch.setattr(he, "DETECTOR", detector)
        return detector

    return use


def test_the_hub_lite_port_is_asked_before_the_full_hub_port():
    assert [url.rsplit(":", 1)[1] for url in he.DETECTOR.urls] == ["8020", "8000"]


def test_the_first_address_that_answers_as_a_hub_wins(serve, closed_port, detect_among):
    lite, full = serve(HUB_LITE), serve(HUB)
    detect_among(lite, full)
    assert he.resolve("") == he.HubEndpoint(lite, resolver.SOURCE_DETECTED)
    detect_among(closed_port, full)
    assert he.resolve("") == he.HubEndpoint(full, resolver.SOURCE_DETECTED)


@pytest.mark.parametrize("body, status, why", [
    ({"ok": True}, 200, "not as a local hub"),
    ({"ok": True, "service": "some-other-app"}, 200, "not as a local hub"),
    (b"<html>hello</html>", 200, "not as a local hub"),
    (HUB, 404, "HTTP 404"),
])
def test_another_service_on_the_port_is_not_taken_for_the_hub(serve, closed_port, detect_among, body, status, why):
    detect_among(closed_port, serve(body, status))
    got = he.resolve("")
    assert (got.url, got.source) == ("", resolver.SOURCE_UNKNOWN)
    assert "nothing answered" in got.reason and why in got.reason


def test_a_saved_address_wins_and_nothing_is_probed(serve, detect_among, monkeypatch):
    detect_among(serve(HUB_LITE))
    monkeypatch.setattr(resolver, "why_not_a_hub", lambda *a: pytest.fail("probed with an address saved"))
    assert he.resolve(" http://saved.test:1 ") == he.HubEndpoint("http://saved.test:1", resolver.SOURCE_SAVED)
    assert he.speech("", "http://saved.test:1").url == "http://saved.test:1/v1"
    assert he.speech("http://speech.test/v1", "http://saved.test:1").url == "http://speech.test/v1"


def test_the_machine_file_is_used_unprobed_until_an_address_is_saved(machine_file, monkeypatch):
    machine_file.write_text('local_llm_hub_lite = "http://machine.test:7"\n', encoding="utf-8")
    monkeypatch.setattr(resolver, "why_not_a_hub", lambda *a: pytest.fail("probed with a machine file"))
    assert he.resolve("") == he.HubEndpoint("http://machine.test:7", resolver.SOURCE_MACHINE)
    assert he.speech("", "").url == "http://machine.test:7/v1"
    assert he.resolve("http://saved.test:1").source == resolver.SOURCE_SAVED
    machine_file.write_text('local_llm_hub_lite = "machine.test:7"\n', encoding="utf-8")
    assert (he.resolve("").url, he.resolve("").source) == ("", resolver.SOURCE_UNKNOWN)


def test_a_result_is_reused_until_it_is_old_then_probed_again(detect_among, monkeypatch):
    now = [100.0]
    asked: List[str] = []
    monkeypatch.setattr(resolver, "why_not_a_hub", lambda url, fetch: asked.append(url) or "nothing answered")
    detector = detect_among("http://one.test", clock=lambda: now[0])
    assert detector.cached() == (None, False)
    detector.detect()
    now[0] += resolver.CACHE_SECONDS - 1
    detector.detect()
    assert len(asked) == 1 and detector.cached()[1] is True
    now[0] += 2
    assert detector.cached()[1] is False
    detector.detect()
    assert len(asked) == 2


def test_a_failure_summary_is_asked_of_the_detected_hub(serve, detect_among, monkeypatch):
    hub = serve(HUB)
    detect_among(hub)
    asked: List[str] = []
    monkeypatch.setattr(notifications.llm_client, "summarize", lambda base, *a, **k: asked.append(base) or "why")
    assert notifications.summarise_failure("boom", base_url="") == "why"
    assert asked == [hub]


def test_with_no_speech_url_dictation_goes_to_the_detected_hub_without_the_key(
    webapp_client, loopback_client, serve, detect_among, monkeypatch,
):
    client, _, _ = webapp_client
    hub = serve(HUB_LITE)
    detect_among(hub)
    client.post("/api/config", json={"speech_enabled": True, "speech_api_key": "someone-elses-key"})
    seen = []
    monkeypatch.setattr(speech_client, "transcribe_upload",
                        lambda base, model, key, *a: seen.append((base, key)) or {"transcript": "hi", "silent": False})
    assert client.post("/api/transcribe", files={"file": ("a.wav", b"audio", "audio/wav")}).status_code == 200
    assert seen == [(f"{hub}/v1", "")]

    body = client.get("/api/config").json()
    assert body["llm_hub"] == body["llm_hub_local"] == {"url": hub, "source": "detected", "reason": ""}
    assert body["speech"]["endpoint"]["url"] == f"{hub}/v1"


def test_with_no_hub_dictation_says_why(webapp_client, loopback_client, closed_port, detect_among):
    client, _, _ = webapp_client
    detect_among(closed_port)
    client.post("/api/config", json={"speech_enabled": True})
    resp = client.post("/api/transcribe", files={"file": ("a.wav", b"audio", "audio/wav")})
    assert resp.status_code == 503
    assert "no hub found" in resp.json()["detail"] and "nothing answered" in resp.json()["detail"]
    assert client.get("/api/config").json()["llm_hub"]["source"] == "unknown"
