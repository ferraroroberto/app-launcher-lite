"""The live address and hostname verdicts (src/remote_access.py) and their callers.

All hosts and addresses are invented or from private and documentation ranges.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from src import app_links, private_network, remote_access
from tests._auth import AUTH_HEADER

LIVE = "10.9.0.4"
OLD = "10.9.0.200"
NAME = "pc.corp.example"


@pytest.fixture(autouse=True)
def _machine(monkeypatch):
    """A PC with one LAN and one VPN address; ``NAME`` still points at an old one."""
    records = {NAME: (OLD,), "fresh.corp.example": (LIVE, "2001:db8::4")}
    remote_access.reset()
    monkeypatch.setattr(remote_access, "resolve", records.get)
    monkeypatch.setattr(remote_access, "interface_addresses", lambda: ("100.64.0.9", LIVE, "2001:db8::9"))
    monkeypatch.setattr(private_network, "refresh", lambda: True)
    monkeypatch.setattr(private_network, "current", lambda: None)
    monkeypatch.setattr(remote_access.socket, "getfqdn", lambda: "barename")
    yield
    remote_access.reset()
    app_links.reset()


@pytest.mark.parametrize(("name", "verdict"), [
    (NAME, remote_access.STALE),
    ("fresh.corp.example", remote_access.HERE),
    ("missing.corp.example", remote_access.UNKNOWN),
])
def test_a_hostname_is_judged_against_the_active_addresses(name, verdict) -> None:
    found = remote_access.refresh(name)
    assert [(h.name, h.verdict) for h in found.hostnames] == [(name, verdict)]
    assert remote_access.is_stale(name.upper() + ".") is (verdict == remote_access.STALE)
    assert (found.address, found.others) == (LIVE, ("100.64.0.9",))


def test_unreadable_adapters_judge_nothing(monkeypatch) -> None:
    monkeypatch.setattr(remote_access, "interface_addresses", lambda: None)
    found = remote_access.refresh(NAME)
    assert (found.adapters_read, found.address, found.hostnames[0].verdict) == (False, None, remote_access.UNKNOWN)


def test_the_address_is_the_routed_one_only_while_it_is_active() -> None:
    local = ("100.64.0.9", LIVE, "203.0.113.5")
    assert remote_access.pick_address(local, "100.64.0.9") == "100.64.0.9"
    assert remote_access.pick_address(local, OLD) == LIVE
    assert remote_access.pick_address(("203.0.113.5",), OLD) is None
    assert remote_access.pick_address(None, OLD) == OLD


def test_an_app_link_takes_the_active_address_over_a_stale_hostname() -> None:
    remote_access.refresh(NAME)
    request = type("R", (), {"headers": {}, "url": type("U", (), {"hostname": "127.0.0.1"})()})()
    assert app_links.link_host(request, NAME) == LIVE
    assert app_links.link_host(request, "other.corp.example") == "other.corp.example"


def test_the_endpoint_hands_out_a_code_without_a_credential(webapp_client, monkeypatch) -> None:
    from app.webapp.routers.settings import phone_access as route

    client, app, _ = webapp_client
    app.state.app_config = replace(app.state.app_config, tailnet_host=NAME)
    monkeypatch.setattr(route, "probe_scheme", lambda port: "https")
    monkeypatch.setattr(route, "port_addresses", lambda port: ("0.0.0.0",))
    body = client.get("/api/phone-access", headers=AUTH_HEADER).json()
    port = body["url"].rsplit(":", 1)[1].rstrip("/")
    assert body["url"] == f"https://{LIVE}:{port}/" and body["qr_svg"].startswith("<?xml")
    assert [(h["verdict"], h["url"]) for h in body["hostnames"]] == [("stale", f"https://{NAME}:{port}/")]
    monkeypatch.setattr(route, "port_addresses", lambda port: ("127.0.0.1",))
    body = client.get("/api/phone-access", headers=AUTH_HEADER).json()
    assert (body["this_pc_only"], body["url"], body["qr_svg"]) == (True, None, None)
