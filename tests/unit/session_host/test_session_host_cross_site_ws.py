"""The session-host's terminal socket refuses another site's page.

It binds loopback, and a page open in the PC's browser can open a WebSocket to
loopback without a preflight. The webapp's own proxy and a script send neither
browser header, so they connect as before.
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.webapp.session_host import server

_OTHER_SITE = [
    {"sec-fetch-site": "cross-site"},
    {"origin": "https://evil.example", "host": "127.0.0.1:8466"},
    {"origin": "null", "host": "127.0.0.1:8466"},
]
_THE_CALLERS_OWN = [{}, {"origin": "http://127.0.0.1:8466", "host": "127.0.0.1:8466"}]


@pytest.mark.parametrize("headers", _OTHER_SITE)
def test_another_sites_page_is_refused_before_the_handshake(headers):
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with TestClient(server.app).websocket_connect("/sessions/s1/ws", headers=headers):
            pass
    assert excinfo.value.code == 4403


@pytest.mark.parametrize("headers", _THE_CALLERS_OWN)
def test_the_proxy_and_scripts_reach_the_session_lookup(headers):
    # 4404 = the gate passed and the lookup found no such session.
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with TestClient(server.app).websocket_connect("/sessions/s1/ws", headers=headers):
            pass
    assert excinfo.value.code == 4404
