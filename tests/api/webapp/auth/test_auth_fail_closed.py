"""The HTTP auth gate fails closed, and loopback trust stops at a proxy.

The webapp binds every interface so a phone on a VPN or the home network can
reach it, so the gate is all that stands between that network and the API:

* with no credential configured, a caller from another address is refused,
  never let through;
* a request a reverse proxy on this PC forwarded connects from loopback but is
  not the PC, so it never skips the gate, whichever loopback address it uses.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.middleware import terminal_gate, trust

PROTECTED = "/api/config"
TOKEN = "fail-closed-token"


def _client(app, host: str) -> TestClient:
    return TestClient(app, client=(host, 50000))


@pytest.fixture
def app_without_credentials(webapp_client):
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = ""
    app.state.webapp_config.api_tokens = []
    return app


@pytest.fixture
def app_with_token(webapp_client):
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = TOKEN
    return app


@pytest.mark.parametrize("host", ["192.168.1.20", "100.64.0.7", "10.8.0.3"])
def test_remote_caller_is_refused_when_no_credential_is_configured(app_without_credentials, host):
    resp = _client(app_without_credentials, host).get(PROTECTED)
    assert resp.status_code == 401
    assert "not configured" in resp.json()["detail"]


@pytest.mark.parametrize("path", ["/", "/healthz"])
def test_shell_and_liveness_stay_open_with_no_credential(app_without_credentials, path):
    assert _client(app_without_credentials, "192.168.1.20").get(path).status_code == 200


def test_the_pc_itself_needs_no_credential(app_without_credentials):
    assert _client(app_without_credentials, "127.0.0.1").get(PROTECTED).status_code == 200


def test_remote_caller_with_the_token_passes(app_with_token):
    client = _client(app_with_token, "10.8.0.3")
    resp = client.get(PROTECTED, headers={"Authorization": f"Bearer {TOKEN}"})
    assert resp.status_code == 200


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
@pytest.mark.parametrize(
    "header",
    [
        ("X-Forwarded-For", "100.64.0.7"),
        ("Forwarded", "for=100.64.0.7"),
        ("X-Real-IP", "100.64.0.7"),
        ("Tailscale-Funnel-Request", "?1"),
    ],
)
def test_a_proxied_loopback_request_is_not_the_pc(app_with_token, host, header):
    """A local reverse proxy dials loopback; its forwarding header says the
    caller is someone else, so the token is required."""
    resp = _client(app_with_token, host).get(PROTECTED, headers=[header])
    assert resp.status_code == 401


@pytest.mark.parametrize("header", ["x-forwarded-for", "forwarded", "x-real-ip", "tailscale-funnel-request"])
def test_is_pc_itself_refuses_proxy_headers(header):
    assert trust.is_pc_itself("::1", {header: "x"}) is False
    assert trust.is_pc_itself("127.0.0.1", {header: "x"}) is False


def test_terminal_socket_is_refused_when_no_credential_is_configured():
    cfg = SimpleNamespace(
        tailnet_allowlist=[], terminal_allow_private_lan=False,
        auth_token="", api_tokens=[], webauthn_rp_id="", webauthn_origin="",
    )
    socket = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(webapp_config=cfg)),
        client=SimpleNamespace(host="100.64.0.7"),
        headers={}, query_params={}, url=SimpleNamespace(path="/ws"),
    )
    code, reason = terminal_gate.ws_terminal_gate(socket) or (None, "")
    assert code == 4401 and "not configured" in reason


def test_job_stream_socket_is_refused_when_no_credential_is_configured(app_without_credentials):
    client = _client(app_without_credentials, "192.168.1.20")
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/api/jobs/demo/runs/demo/stream") as socket:
            socket.receive_json()
    assert closed.value.code == 4401
