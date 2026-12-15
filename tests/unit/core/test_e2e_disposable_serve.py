"""The disposable webapp keeps an idle connection open and drops a closed one.

Whatever server module the e2e autoboot spawns is started here with a stub
app. ``http.client`` reuses its socket without checking it first, so a server
that closed it while idle fails the second request every time, where a pooled
client fails only when it sends just as the close happens. A server that holds
a connection its client has closed keeps an open file for each one, and a Mac
shell allows 256.
"""

from __future__ import annotations

import contextlib
import http.client
import pathlib
import re
import socket
import subprocess
import sys
import time
from typing import Any, Callable, Iterator

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent.parent
# The stub app's import path for the server process (pytest imports this file
# under a shorter name).
_THIS_MODULE = ".".join(pathlib.Path(__file__).relative_to(REPO_ROOT).with_suffix("").parts)
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
# Past hypercorn's 5 s default idle timeout.
_IDLE_S = 6.5


async def stub_app(scope: dict, receive: Any, send: Any) -> None:
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
    await send({"type": "http.response.body", "body": b"ok"})


def _autoboot_server_module() -> str:
    source = (REPO_ROOT / "tests" / "e2e" / "fixtures" / "autoboot.py").read_text(encoding="utf-8")
    modules = re.findall(r'"-m",\s*"([\w.]+)"', source)
    assert len(modules) == 1, f"expected one -m spawn in autoboot.py, found {modules}"
    return modules[0]


def _get(conn: http.client.HTTPConnection) -> bytes:
    conn.request("GET", "/")
    return conn.getresponse().read()



def _connect_once_listening(conn: http.client.HTTPConnection, waiting: Callable[[], bool]) -> None:
    """Connect ``conn`` once the server listens; ``waiting()`` false fails the wait.

    On Windows a connect to a loopback port in the ephemeral range with no
    listener yet can connect the socket to itself (TCP simultaneous open), and
    a request on it reads back its own bytes, so that is not the server either.
    """
    while True:
        try:
            conn.connect()
            if conn.sock.getsockname() != conn.sock.getpeername():
                return
            conn.close()
        except OSError:
            pass
        assert waiting(), "server did not start"
        time.sleep(0.1)

@contextlib.contextmanager
def _connected_to_the_autoboot_server() -> Iterator[http.client.HTTPConnection]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen(
        [sys.executable, "-m", _autoboot_server_module(), "--port", str(port),
         "--app", f"{_THIS_MODULE}:stub_app"],
        cwd=str(REPO_ROOT), stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW,
    )
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        deadline = time.monotonic() + 20
        _connect_once_listening(
            conn, lambda: server.poll() is None and time.monotonic() < deadline
        )
        yield conn
    finally:
        conn.close()
        server.kill()
        server.wait(timeout=10)


def test_the_autoboot_server_keeps_an_idle_connection_open() -> None:
    with _connected_to_the_autoboot_server() as conn:
        assert _get(conn) == b"ok"
        time.sleep(_IDLE_S)
        assert _get(conn) == b"ok"


def test_the_autoboot_server_closes_a_connection_its_client_closed() -> None:
    with _connected_to_the_autoboot_server() as conn:
        assert _get(conn) == b"ok"
        # End only the sending side, so the server's own close stays observable.
        conn.sock.shutdown(socket.SHUT_WR)
        conn.sock.settimeout(5)
        assert conn.sock.recv(1) == b""


def test_a_socket_connected_to_itself_is_not_the_server() -> None:
    """The readiness wait closes a self-connected socket and connects again."""
    socks = [(("127.0.0.1", 50001), ("127.0.0.1", 50001)), (("127.0.0.1", 50002), ("127.0.0.1", 50000))]

    class Conn:
        sock: Any = None
        closed = 0

        def connect(self) -> None:
            local, peer = socks.pop(0)
            self.sock = type("Sock", (), {"getsockname": lambda _s: local, "getpeername": lambda _s: peer})()

        def close(self) -> None:
            self.closed += 1

    conn = Conn()
    _connect_once_listening(conn, lambda: True)  # type: ignore[arg-type]
    assert conn.closed == 1 and conn.sock.getpeername() == ("127.0.0.1", 50000)
