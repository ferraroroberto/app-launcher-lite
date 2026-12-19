"""Loopback trust never extends to another site's page, on a WebSocket handshake.

WebSockets have no CORS, so a page open in the PC's browser can open one to
loopback without asking first. A handshake the browser marks as another site's
(``Sec-Fetch-Site: cross-site``, or an ``Origin`` that is not the host) loses
the loopback bypass; a script on the PC and the launcher's own page keep it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from src.middleware.terminal_gate import ws_terminal_gate

_OTHER_SITE = [
    {"sec-fetch-site": "cross-site"},
    {"origin": "https://evil.example", "host": "127.0.0.1:8465"},
    {"origin": "null", "host": "127.0.0.1:8465"},
]
_THE_PCS_OWN = [{}, {"origin": "https://127.0.0.1:8465", "host": "127.0.0.1:8465"}]


def _stub_socket(headers: dict) -> SimpleNamespace:
    cfg = SimpleNamespace(auth_token="scratch-token", api_tokens=[], webauthn_rp_id="", webauthn_origin="")
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(webapp_config=cfg)),
        client=SimpleNamespace(host="127.0.0.1"),
        headers=headers,
        query_params={},
        url=SimpleNamespace(path="/api/screen/ws"),
    )


@pytest.mark.parametrize("headers", _OTHER_SITE)
def test_terminal_gate_refuses_another_sites_page_over_loopback(headers):
    refusal = ws_terminal_gate(_stub_socket(headers), label="screen")
    assert refusal is not None and refusal[0] == 4403


@pytest.mark.parametrize("headers", _THE_PCS_OWN)
def test_terminal_gate_keeps_the_pcs_own_callers(headers):
    assert ws_terminal_gate(_stub_socket(headers), label="screen") is None


@pytest.mark.parametrize("headers", _OTHER_SITE)
def test_job_stream_refuses_another_sites_page_over_loopback(webapp_client, headers):
    _, app, _ = webapp_client
    local = TestClient(app, client=("127.0.0.1", 50000))
    with local.websocket_connect("/api/jobs/x/runs/y/stream", headers=headers) as ws:
        assert ws.receive()["code"] == 4403


@pytest.mark.parametrize("headers", _THE_PCS_OWN)
def test_job_stream_keeps_the_pcs_own_callers(webapp_client, headers):
    # 4404 = the gate passed and the run lookup refused the made-up run.
    _, app, _ = webapp_client
    local = TestClient(app, client=("127.0.0.1", 50000))
    with local.websocket_connect("/api/jobs/x/runs/y/stream", headers=headers) as ws:
        assert ws.receive()["code"] == 4404
