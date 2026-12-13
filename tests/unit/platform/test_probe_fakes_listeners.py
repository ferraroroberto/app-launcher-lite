"""Listener and port probes, fed each platform's answer shape (probe fake ratchet).

Windows' listener scan names every owner. macOS and Linux list every user's listeners but name
only the owners a non-root user may read. psutil's socket table gives the bound addresses: macOS
refuses it, Linux answers it with another user's socket left without a pid.
A connect probe gets a different refusal number on each. All rows and numbers are invented.
"""

from __future__ import annotations

import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, List, Optional, Sequence

import psutil
import pytest

import app.webapp.manager as manager
from app.tray import registered_trays
from src import diagnostics
from src.launching import process_checkout
from src.ports_scan import scan_listeners

PLATFORMS = ("win32", "darwin", "linux")
PORT = 4242
ECONNREFUSED = {"win32": 10061, "darwin": 61, "linux": 111}
APP_PROCESS_NAME = {"win32": "pythonw.exe", "darwin": "Python", "linux": "python3.12"}


def _conn(pid: Optional[int], ip: str, port: int = PORT) -> SimpleNamespace:
    return SimpleNamespace(pid=pid, status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip=ip, port=port))


def _run_as(platform: str, rows: List[SimpleNamespace]) -> Callable[..., SimpleNamespace]:
    """The scan's commands as ``platform`` prints ``rows``: the table names every
    listener, ``lsof`` skips a socket whose owner is hidden."""
    table = [(f"[{r.laddr.ip}]" if ":" in r.laddr.ip else r.laddr.ip, r.laddr.port, r.pid) for r in rows]

    def run(argv: Sequence[str], timeout: float) -> SimpleNamespace:
        if argv[0] == "lsof":
            out = [f"p{pid}\nf3\nn{host}:{port}" for host, port, pid in table if pid]
        elif argv[0] == "ss":
            out = ["State Recv-Q Send-Q Local Address:Port Peer Address:Port"]
            out += [f"LISTEN 0 128 {host}:{port} 0.0.0.0:*" for host, port, _ in table]
        elif platform == "darwin":
            out = ["Proto Recv-Q Send-Q  Local Address  Foreign Address  (state)"]
            out += [f"tcp4 0 0 {host.strip('[]')}.{port} *.* LISTEN" for host, port, _ in table]
        else:
            out = ["  Proto  Local Address  Foreign Address  State  PID"]
            out += [f"  TCP  {host}:{port}  0.0.0.0:0  LISTENING  {pid or 0}" for host, port, pid in table]
        return SimpleNamespace(returncode=0, stdout="".join(f"{line}\n" for line in out), stderr="")

    return run


def _scan_with(monkeypatch, platform: str, run: Callable[..., Any]) -> None:
    monkeypatch.setattr(
        diagnostics, "scan_listeners",
        lambda port=None: scan_listeners(port, runner=run, platform=platform), raising=False,
    )


def _socket_table(monkeypatch, platform: str, rows: List[SimpleNamespace]) -> None:
    """Make the scan and psutil answer for ``rows`` the way ``platform`` does for an unprivileged user."""
    def table(**_kw):
        if platform == "darwin":
            raise psutil.AccessDenied()
        return rows

    monkeypatch.setattr(psutil, "net_connections", table)
    _scan_with(monkeypatch, platform, _run_as(platform, rows))


@pytest.mark.parametrize("platform", PLATFORMS)
def test_listener_pids_by_platform(monkeypatch, platform: str) -> None:
    rows = [_conn(11, "127.0.0.1"), _conn(22, "::"), _conn(33, "192.0.2.10"), _conn(44, "0.0.0.0", PORT + 1)]
    if platform != "win32":
        rows.append(_conn(None, "0.0.0.0", PORT + 2))  # another user's port hides only itself
    _socket_table(monkeypatch, platform, rows)
    assert diagnostics.listener_pids(PORT) == [11, 22, 33]
    assert process_checkout.probe_listener_pids(PORT) == [11, 22]
    assert diagnostics.listener_pids(PORT + 9) == []
    if platform != "win32":
        assert diagnostics.listener_pids(PORT + 2) is None  # a hidden owner is never "nobody"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_refused_scan_is_unknown_by_platform(monkeypatch, scan_reason, platform: str) -> None:
    def refused(argv: Sequence[str], timeout: float) -> Any:
        raise PermissionError("operation not permitted")

    _scan_with(monkeypatch, platform, refused)
    assert diagnostics.listener_pids(PORT) is None
    with pytest.raises(diagnostics.ListenerScanUnavailable, match="refused: "):
        diagnostics.list_app_listeners()
    assert "(refused)" in scan_reason()  # what a failing listener test prints


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_port_is_bound_wherever_any_process_listens_on_it(monkeypatch, platform: str) -> None:
    rows = [_conn(11, "127.0.0.1"), _conn(22, "192.0.2.10"), _conn(33, "0.0.0.0", PORT + 1)]
    if platform == "linux":
        rows.append(_conn(None, "::1"))  # another user's socket still counts as a bind
    _socket_table(monkeypatch, platform, rows)
    expected = {
        "win32": ("127.0.0.1", "192.0.2.10"),
        "darwin": None,  # the table is refused: unknown, never "nothing" or a partial list
        "linux": ("127.0.0.1", "192.0.2.10", "::1"),
    }[platform]
    assert diagnostics.listener_addresses(PORT) == expected


@pytest.mark.parametrize("platform", PLATFORMS)
def test_app_listeners_by_platform(monkeypatch, platform: str) -> None:
    rows = [_conn(11, "0.0.0.0")]
    _socket_table(monkeypatch, platform, rows)
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(
        name=lambda: APP_PROCESS_NAME[platform], exe=lambda: "", cwd=lambda: "",
        cmdline=lambda: [], ppid=lambda: 1,
    ))
    # macOS still refuses psutil the addresses, so they are unread there: empty, never loopback.
    addresses = () if platform == "darwin" else ("0.0.0.0",)
    assert [(o.pid, o.port, o.name, o.addresses) for o in diagnostics.list_app_listeners()] == [
        (11, PORT, APP_PROCESS_NAME[platform], addresses)
    ]
    if platform != "win32":
        _socket_table(monkeypatch, platform, [*rows, _conn(None, "0.0.0.0", PORT + 1)])
        with pytest.raises(diagnostics.ListenerScanUnavailable, match="partial: "):  # unknown, not "no apps"
            diagnostics.list_app_listeners()


@pytest.mark.parametrize("platform, refusal", [
    ("win32", psutil.AccessDenied(11)),  # an elevated owner
    ("darwin", psutil.ZombieProcess(11)),
    ("linux", PermissionError(13, "permission denied")),  # /proc/<pid>/cwd of another user
], ids=PLATFORMS)
def test_an_unreadable_working_directory_is_unknown_by_platform(
    monkeypatch, tmp_path: Path, platform: str, refusal: BaseException
) -> None:
    def process(pid: int) -> Any:
        def cwd() -> str:
            if pid == 11:
                raise refusal
            return str(tmp_path)
        return SimpleNamespace(cwd=cwd)

    monkeypatch.setattr(psutil, "Process", process)
    _socket_table(monkeypatch, platform, [_conn(22, "127.0.0.1")])
    assert process_checkout.port_owner(PORT, tmp_path).state == process_checkout.OURS
    _socket_table(monkeypatch, platform, [_conn(11, "127.0.0.1"), _conn(22, "::1")])
    assert process_checkout.port_owner(PORT, tmp_path).state == process_checkout.UNKNOWN


class _FakeSocket:
    """A TCP socket whose connect answers with ``errno`` and records who it dialled and how long it would wait."""

    def __init__(self, errno: int, dialled: list) -> None:
        self._errno, self._dialled = errno, dialled
        self._wait: Optional[float] = None

    def __enter__(self) -> "_FakeSocket":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def settimeout(self, seconds: float) -> None:
        self._wait = seconds

    def connect_ex(self, address: tuple) -> int:
        self._dialled.append((address, self._wait))
        return self._errno


def _fake_socket_module(errno: int, dialled: list) -> SimpleNamespace:
    return SimpleNamespace(
        AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM,
        socket=lambda *_a: _FakeSocket(errno, dialled),
    )


@pytest.mark.parametrize("platform", PLATFORMS)
def test_connect_probes_by_platform(monkeypatch, platform: str) -> None:
    webapp = manager.WebappManager(manager.WebappManagerConfig(host="0.0.0.0", port=PORT))
    for errno, listening in ((0, True), (ECONNREFUSED[platform], False)):
        dialled: list = []
        fake = _fake_socket_module(errno, dialled)
        monkeypatch.setattr(manager, "socket", fake)
        monkeypatch.setattr(registered_trays, "socket", fake)
        assert webapp.is_port_in_use() is listening
        assert registered_trays.port_listening(PORT) is listening
        # The wildcard bind address is not dialable on every platform; loopback is.
        # A platform that drops the packet instead of refusing it waits only this long.
        assert dialled == [
            (("127.0.0.1", PORT), manager._PORT_PROBE_TIMEOUT_S),
            (("127.0.0.1", PORT), registered_trays._PORT_PROBE_TIMEOUT_S),
        ]


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_bound_address_is_dialled_as_itself_by_platform(platform: str) -> None:
    assert manager.probe_url("https", manager.ALL_INTERFACES, PORT) == f"https://127.0.0.1:{PORT}"
    assert manager.probe_url("http", "192.0.2.10", PORT) == f"http://192.0.2.10:{PORT}"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_the_scheme_handshake_dials_loopback_only_by_platform(monkeypatch, platform: str) -> None:
    dialled: list = []

    def refused(address: tuple, timeout: float) -> Any:
        dialled.append(address)
        raise ConnectionRefusedError(ECONNREFUSED[platform], "refused")

    monkeypatch.setattr(diagnostics.socket, "create_connection", refused)
    assert diagnostics.detect_local_scheme(PORT) == "http"
    assert dialled == [("127.0.0.1", PORT)]
