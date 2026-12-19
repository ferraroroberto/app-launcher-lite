"""The passkey enrollment window opens only for the PC itself.

The tray opens it deliberately, so the route decides through the same
``trust.is_pc_itself`` rule as every other PC-only route: a loopback caller
that a proxy or tunnel on this machine forwarded is not the PC.
"""

from __future__ import annotations

from tests._pc_trust import treat_testclient_as_pc

ORIGIN = {"Origin": "http://testserver"}
WINDOW = "/api/webauthn/enroll/window"


def test_the_pc_itself_opens_the_window(webapp_client, monkeypatch) -> None:
    client, _app, _ = webapp_client
    treat_testclient_as_pc(monkeypatch)
    res = client.post(WINDOW, json={"seconds": 60}, headers=ORIGIN)
    assert res.status_code == 200
    assert res.json()["enrollment_open"] is True


def test_a_loopback_hop_of_a_proxy_cannot_open_it(webapp_client, monkeypatch) -> None:
    client, _app, _ = webapp_client
    treat_testclient_as_pc(monkeypatch)
    forwarded = {**ORIGIN, "X-Forwarded-For": "203.0.113.9"}
    res = client.post(WINDOW, json={"seconds": 60}, headers=forwarded)
    assert res.status_code == 403


def test_a_remote_caller_cannot_open_it(webapp_client) -> None:
    client, _app, _ = webapp_client
    res = client.post(WINDOW, json={"seconds": 60}, headers=ORIGIN)
    assert res.status_code == 403
