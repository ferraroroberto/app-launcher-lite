"""The session-host refuses a request a browser page sent.

It binds loopback, but a page open in this PC's browser can still reach a
loopback port, and a browser always names an ``Origin`` on a socket handshake
and on a cross-site write (and ``Sec-Fetch-Site`` on every request). Its
callers (the webapp's proxy, the console tooling) are Python clients that send
none, so either header is refused on both protocols before any session is
looked up. A page on a rebound hostname sends an ``Origin`` that matches its own
``Host``, so a same-origin pair is refused too.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.webapp.session_host import server

_PAGES = [
    {"Origin": "https://another-site.example"},
    {"Origin": "null"},
    {"Origin": "http://rebound.example:8466", "Host": "rebound.example:8466"},
    {"Sec-Fetch-Site": "cross-site"},
]


@pytest.mark.parametrize("headers", _PAGES)
def test_a_browser_pages_http_request_is_refused(headers):
    client = TestClient(server.app)

    assert client.post("/sessions", headers=headers, content="{}").status_code == 403
    assert client.get("/sessions", headers=headers).status_code == 403


def test_a_caller_without_browser_headers_is_served():
    client = TestClient(server.app)

    assert client.get("/healthz").status_code == 200


@pytest.mark.parametrize("headers", _PAGES)
def test_a_browser_pages_socket_is_refused_before_the_session_is_looked_up(headers):
    client = TestClient(server.app)

    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("/sessions/no-such-sid/ws", headers=headers):
            pass

    assert refused.value.code == 4403


def test_a_caller_without_browser_headers_reaches_the_session_lookup():
    # 4404 = the gate passed and the lookup found no such session.
    client = TestClient(server.app)

    with pytest.raises(WebSocketDisconnect) as missing:
        with client.websocket_connect("/sessions/no-such-sid/ws"):
            pass

    assert missing.value.code == 4404
