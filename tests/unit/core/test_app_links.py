"""The address and scheme of an app link (src/app_links.py).

Open and Copy URL, on a running app and on an Other ports row, take the host the
page was opened at, else the private address the PC load sheet shows, else
``tailnet_host``. A listener's scheme is kept only once a probe got an answer.
The probe is fed each platform's refusal number (probe fake ratchet). All
hosts and addresses are invented or from documentation ranges.
"""

from __future__ import annotations

import socket
from dataclasses import replace
from types import SimpleNamespace
from typing import List, Optional

import psutil
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.webapp.routers import misc
from app.webapp.routers.machine import apps as apps_router
from src import app_links, diagnostics, private_network, remote_access
from src.diagnostics import PortOwner
from src.ports_scan import Listener
from tests._auth import AUTH_HEADER

PRIVATE = "192.0.2.10"
STALE = "other-pc.example-tailnet.ts.net"
PHONE = "pc.example-tailnet.ts.net"
ECONNREFUSED = {"win32": 10061, "darwin": 61, "linux": 111}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    app_links.reset()
    monkeypatch.setattr(private_network, "current", lambda: PRIVATE)
    monkeypatch.setattr(remote_access, "is_stale", lambda name: False)
    yield
    app_links.reset()


def _request(host: str, **headers: str) -> Request:
    raw = [(b"host", host.encode())] + [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    return Request({
        "type": "http", "scheme": "http", "method": "GET", "path": "/", "query_string": b"",
        "headers": raw, "server": ("testserver", 80),
    })


@pytest.mark.parametrize(("page", "headers", "expected"), [
    (f"{PHONE}:8465", {}, PHONE),
    ("100.64.0.7:8465", {}, "100.64.0.7"),
    ("[2001:db8::7]:8465", {}, "[2001:db8::7]"),
    ("127.0.0.1:8465", {}, PRIVATE),
    ("localhost:8465", {}, PRIVATE),
    ("[::1]:8465", {}, PRIVATE),
    ("launcher.example.com", {"cf_ray": "abc"}, PRIVATE),  # the tunnel never reaches an app
])
def test_link_host_prefers_the_page_host_then_the_private_address(page, headers, expected) -> None:
    assert app_links.link_host(_request(page, **headers), STALE) == expected


def test_tailnet_host_is_only_the_last_choice_and_the_source_is_logged(monkeypatch, caplog) -> None:
    monkeypatch.setattr(private_network, "current", lambda: None)
    with caplog.at_level("INFO", logger="launcher.app_links"):
        for _ in range(3):
            assert app_links.link_host(_request("127.0.0.1"), f" {STALE} ") == STALE
        assert app_links.link_host(_request("127.0.0.1"), "") is None
    assert [r.getMessage() for r in caplog.records] == [
        f"ℹ️ app links: host {STALE} from tailnet_host",
        "ℹ️ app links: host unknown from nothing",
    ]


class _Inline:
    def submit(self, fn, *args):
        fn(*args)


@pytest.mark.parametrize(("page", "host"), [("127.0.0.1:8465", PRIVATE), (f"{PHONE}:8465", PHONE)])
def test_listener_rows_use_the_same_host_per_caller(webapp_client, monkeypatch, page, host) -> None:
    client, app, _ = webapp_client
    probes: List[int] = []

    def probe(port: int) -> str:
        probes.append(port)
        return "https" if port == 8443 else "http"

    monkeypatch.setattr(app_links, "probe_scheme", probe)
    monkeypatch.setattr(misc, "list_app_listeners", lambda: [
        PortOwner(pid=11, port=8501, name="pythonw.exe"),
        PortOwner(pid=12, port=8443, name="python.exe"),
    ])
    app.state.app_config = replace(app.state.app_config, tailnet_host=STALE)
    sampler = misc.listeners_sampler(app)
    sampler.executor = _Inline()
    headers = {"host": page}
    client.get("/api/ports/probe", headers=headers)  # the demand
    assert sampler.maybe_scan() is True
    sampler._last_finished = None
    assert sampler.maybe_scan() is True  # a second scan reuses each answered scheme

    rows = client.get("/api/ports/probe", headers=headers).json()["listeners"]
    assert {r["port"]: r["url"] for r in rows} == {8501: f"http://{host}:8501/", 8443: f"https://{host}:8443/"}
    assert all("scheme" not in r for r in rows)
    assert sorted(probes) == [8443, 8501]


def test_a_failed_probe_is_tried_again_and_an_answer_is_kept(monkeypatch, caplog) -> None:
    answers: List[Optional[str]] = [None, "https"]
    monkeypatch.setattr(app_links, "probe_scheme", lambda _port: answers.pop(0))
    with caplog.at_level("INFO", logger="launcher.app_links"):
        assert app_links.listener_scheme(11, 8501, now=0.0) == "http"
        assert app_links.listener_scheme(11, 8501, now=8.0) == "https"
        assert app_links.listener_scheme(11, 8501, now=999.0) == "https"  # no third probe
    assert "no answer" in caplog.records[0].getMessage()
    assert "scheme probe: https" in caplog.records[1].getMessage()


def test_a_listener_that_never_answers_is_probed_less_often(monkeypatch) -> None:
    probes: List[int] = []
    monkeypatch.setattr(app_links, "probe_scheme", lambda port: probes.append(port))
    quick = app_links.QUICK_RETRIES + 1
    for scan in range(quick + 3):
        app_links.listener_scheme(11, 8501, now=float(scan))
    assert len(probes) == quick
    app_links.listener_scheme(11, 8501, now=quick + app_links.SLOW_RETRY_SECONDS)
    assert len(probes) == quick + 1
    app_links.forget_gone_listeners(set())  # a gone listener starts over
    app_links.listener_scheme(11, 8501, now=quick + app_links.SLOW_RETRY_SECONDS)
    assert len(probes) == quick + 2


class _Reply:
    """A connected socket that answers ``data`` two bytes at a time."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def settimeout(self, _seconds):
        pass

    def sendall(self, _data):
        pass

    def recv(self, size: int) -> bytes:
        out, self.data = self.data[:min(size, 2)], self.data[min(size, 2):]
        return out


@pytest.mark.parametrize("platform", sorted(ECONNREFUSED))
def test_probe_scheme_is_unknown_unless_the_listener_answered(monkeypatch, platform: str) -> None:
    for failure in (ConnectionRefusedError(ECONNREFUSED[platform], "refused"), socket.timeout("timed out")):
        def refuse(*_a, failure=failure, **_kw):
            raise failure

        monkeypatch.setattr(socket, "create_connection", refuse)
        assert app_links.probe_scheme(4242) is None

    monkeypatch.setattr(app_links, "detect_local_scheme", lambda _port: "http")
    for reply, expected in ((b"HTTP/1.1 405 No\r\n", "http"), (b"\x15\x03\x01\x00\x02", None), (b"", None)):
        monkeypatch.setattr(socket, "create_connection", lambda *_a, reply=reply, **_kw: _Reply(reply))
        assert app_links.probe_scheme(4242) == expected
    monkeypatch.setattr(app_links, "detect_local_scheme", lambda _port: "https")
    assert app_links.probe_scheme(4242) == "https"


_APP_PORT = 8377
_OTHER_DEVICE = "192.0.2.44"
_OWN_ADDRESS = "100.64.0.9"  # this PC's address on a network it is browsed by
_LOOPBACK_URL = f"http://127.0.0.1:{_APP_PORT}/"
_PRIVATE_URL = f"http://{PRIVATE}:{_APP_PORT}/"


def _fake_machine(monkeypatch, app, bound) -> None:
    """A socket table where ``_APP_PORT`` listens on each ``bound`` address, one pid each,
    read through both the Other ports list and the Running card."""
    table = [
        SimpleNamespace(pid=11 + n, status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip=ip, port=_APP_PORT))
        for n, ip in enumerate(bound)
    ]
    monkeypatch.setattr(psutil, "net_connections", lambda **_kw: table)
    rows = [Listener(f"[{ip}]" if ":" in ip else ip, _APP_PORT, 11 + n) for n, ip in enumerate(bound)]
    monkeypatch.setattr(diagnostics, "scan_listeners", lambda port=None: rows)
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {"net": [SimpleNamespace(address=_OWN_ADDRESS)]})
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(
        name=lambda: "python.exe", exe=lambda: "", cwd=lambda: "", cmdline=lambda: [], ppid=lambda: 0,
    ))
    instance = SimpleNamespace(app_id="usage", name="Usage", kind="webapp", pid=11, started_at=1000.0)
    monkeypatch.setattr(apps_router.app_runtime, "prune_dead", lambda: None)
    monkeypatch.setattr(apps_router.app_runtime, "list_running", lambda: [instance])
    monkeypatch.setattr(apps_router, "listening_port_for_pid_tree", lambda _pid: _APP_PORT)
    monkeypatch.setattr(apps_router, "detect_local_scheme", lambda _port: "http")
    monkeypatch.setattr(app_links, "probe_scheme", lambda _port: "http")
    sampler = misc.listeners_sampler(app)
    sampler.executor = _Inline()
    sampler.read()  # the demand
    assert sampler.maybe_scan() is True


@pytest.mark.parametrize(("caller", "page", "bound", "url", "this_pc_only"), [
    pytest.param(_OTHER_DEVICE, PRIVATE, ["127.0.0.1"], None, True, id="loopback-app-from-a-phone"),
    pytest.param(_OTHER_DEVICE, PRIVATE, ["127.0.0.1", "::1"], None, True, id="both-loopbacks"),
    pytest.param("127.0.0.1", "127.0.0.1", ["127.0.0.1"], _LOOPBACK_URL, False, id="from-this-pc"),
    pytest.param(_OWN_ADDRESS, PHONE, ["127.0.0.1"], _LOOPBACK_URL, False, id="this-pc-by-its-own-address"),
    pytest.param("127.0.0.1", "127.0.0.1", ["::1"], f"http://[::1]:{_APP_PORT}/", False, id="ipv6-from-this-pc"),
    pytest.param(_OTHER_DEVICE, PRIVATE, ["0.0.0.0"], _PRIVATE_URL, False, id="all-addresses"),
    pytest.param("127.0.0.1", "127.0.0.1", ["0.0.0.0"], _PRIVATE_URL, False, id="all-from-this-pc"),
    pytest.param(_OTHER_DEVICE, PRIVATE, [PRIVATE], _PRIVATE_URL, False, id="private-address"),
    # A second process answering on the network (a proxy such as `tailscale serve`).
    pytest.param(_OTHER_DEVICE, PRIVATE, ["127.0.0.1", "100.64.0.5"], _PRIVATE_URL, False, id="proxied"),
])
def test_a_loopback_only_app_is_linked_only_for_this_pc(
    webapp_client, monkeypatch, caller, page, bound, url, this_pc_only,
) -> None:
    _, app, _ = webapp_client
    _fake_machine(monkeypatch, app, bound)
    client = TestClient(app, client=(caller, 50000), headers=AUTH_HEADER)
    headers = {"host": f"{page}:8465"}

    rows = [
        client.get("/api/ports/probe", headers=headers).json()["listeners"][0],
        client.get("/api/apps/running", headers=headers).json()["running"][0],
    ]
    assert [(r["url"], r.get("this_pc_only", False)) for r in rows] == [(url, this_pc_only)] * 2


@pytest.mark.parametrize("session_host_port", [8466, 9123])
@pytest.mark.parametrize("page", ["127.0.0.1:8465", f"{PHONE}:8465"])
def test_the_configured_session_host_port_reads_as_the_session_host_with_no_open(
    webapp_client, monkeypatch, page, session_host_port,
) -> None:
    client, app, _ = webapp_client
    cfg = replace(app.state.webapp_config, session_host_port=session_host_port)
    app.state.webapp_config = cfg
    monkeypatch.setattr(app_links, "probe_scheme", lambda _port: "http")
    monkeypatch.setattr(misc, "list_app_listeners", lambda: [
        PortOwner(pid=21, port=cfg.port, name="python.exe", addresses=("0.0.0.0",)),  # port-host-exempt: a wildcard bind
        # No parent listener, as for a detached host; loopback only, as it binds.
        PortOwner(pid=22, port=session_host_port, name="python.exe", addresses=("127.0.0.1",)),  # port-host-exempt: its loopback bind
    ])
    sampler = misc.listeners_sampler(app)
    sampler.executor = _Inline()
    headers = {"host": page}
    client.get("/api/ports/probe", headers=headers)  # the demand
    assert sampler.maybe_scan() is True

    rows = {r["port"]: r for r in client.get("/api/ports/probe", headers=headers).json()["listeners"]}
    host = rows[session_host_port]
    assert (host["app"], host["service"], host["role"]) == ("Session host", "Session host", "session-host")
    assert host["url"] is None
    assert host["this_pc_only"] is False
    assert rows[cfg.port]["role"] == ""
