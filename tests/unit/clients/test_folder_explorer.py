"""Settings > Email's live state: folder-explorer's status read through ``src/clients/folder_explorer.py``.

A real loopback listener stands in for folder-explorer. The four states are pinned, and so is
the rule that a probe which could not establish the fact is never ``available``.
"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator, List

import pytest

from src import app_config
from src.clients import folder_explorer


class FakeExplorer:
    """Answers ``/api/v1/search/status`` with a given status and body; counts the requests."""

    def __init__(self) -> None:
        self.status = 200
        self.body: Any = ok_status()
        self.requests: List[str] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 — the http.server hook name
                fake.requests.append(self.path)
                raw = fake.body if isinstance(fake.body, bytes) else json.dumps(fake.body).encode()
                self.send_response(fake.status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def ok_status(emails_state: str = "ok", reason: Any = None) -> dict:
    return {"schema_version": 1, "state": "ok", "reason": None,
            "folders": {"state": "ok", "reason": None},
            "emails": {"state": emails_state, "reason": reason, "count": 12, "run": "ok"}}


@pytest.fixture
def explorer() -> Iterator[FakeExplorer]:
    fake = FakeExplorer()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_off_answers_without_probing(explorer: FakeExplorer) -> None:
    assert folder_explorer.read_status(False, explorer.port) == {
        "enabled": False, "state": "off", "reason": None, "base_url": None}
    assert explorer.requests == []


def test_off_does_not_even_resolve_a_port(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> int:
        raise AssertionError("the port was read with the switch off")

    monkeypatch.setattr(app_config, "resolve_folder_explorer_port", boom)
    assert folder_explorer.read_status(False)["state"] == "off"


def test_available_when_its_email_part_is_ok(explorer: FakeExplorer) -> None:
    assert folder_explorer.read_status(True, explorer.port) == {
        "enabled": True, "state": "available", "reason": None, "base_url": explorer.url}
    assert explorer.requests == [folder_explorer.STATUS_PATH]


@pytest.mark.parametrize("state, reason", [
    ("not-configured", "no email folders are set"),
    ("indexing", "the first email index is being built"),
    ("error", "the index could not be read"),
])
def test_email_not_set_up_there_carries_folder_explorers_reason(
        explorer: FakeExplorer, state: str, reason: str) -> None:
    explorer.body = ok_status(state, reason)
    got = folder_explorer.read_status(True, explorer.port)
    assert (got["enabled"], got["state"], got["reason"], got["base_url"]) == (
        True, "not-set-up", reason, explorer.url)


def test_a_non_ok_email_part_with_no_reason_still_says_why(explorer: FakeExplorer) -> None:
    explorer.body = ok_status("not-configured", None)
    assert folder_explorer.read_status(True, explorer.port)["reason"] == "its email part reads not-configured"


def test_a_long_reason_is_cut_to_one_line_length(explorer: FakeExplorer) -> None:
    explorer.body = ok_status("error", "x" * 5000)
    assert len(folder_explorer.read_status(True, explorer.port)["reason"]) == 240


def test_not_answering_when_nothing_listens(closed_port: int) -> None:
    got = folder_explorer.read_status(True, closed_port)
    assert (got["enabled"], got["state"], got["base_url"]) == (True, "not-answering", None)
    assert f":{closed_port}" in got["reason"]


@pytest.mark.parametrize("status, body", [
    (500, {"detail": "boom"}),
    (404, {"detail": "Not Found"}),
    (200, b"<html>not json</html>"),
    (200, {"state": "ok"}),
    (200, {"emails": "ok"}),
    (200, {"emails": {"state": 7}}),
    (200, []),
])
def test_an_answer_that_is_not_its_status_is_never_available(
        explorer: FakeExplorer, status: int, body: Any) -> None:
    explorer.status, explorer.body = status, body
    got = folder_explorer.read_status(True, explorer.port)
    assert (got["state"], got["base_url"]) == ("not-answering", explorer.url)
    assert "not with folder-explorer's status" in got["reason"]


def test_a_wedged_answer_is_not_waited_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # An accepted connection that never answers ends at the timeout, as not-answering.
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    monkeypatch.setattr(folder_explorer, "_TIMEOUT", 0.3)
    try:
        got = folder_explorer.read_status(True, listener.getsockname()[1])
    finally:
        listener.close()
    assert got["state"] == "not-answering"


def test_candidates_try_plain_http_then_https() -> None:
    assert folder_explorer.candidates(8453) == ("http://127.0.0.1:8453", "https://127.0.0.1:8453")


def test_the_port_comes_from_config_json(tmp_path: Any) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"webapp": {"folder_explorer_port": 9100}}), encoding="utf-8")
    assert app_config.resolve_folder_explorer_port(config) == 9100
    config.write_text(json.dumps({"webapp": {"folder_explorer_port": "nope"}}), encoding="utf-8")
    assert app_config.resolve_folder_explorer_port(config) == app_config.DEFAULT_FOLDER_EXPLORER_PORT
    assert app_config.resolve_folder_explorer_port(tmp_path / "missing.json") == \
        app_config.DEFAULT_FOLDER_EXPLORER_PORT


