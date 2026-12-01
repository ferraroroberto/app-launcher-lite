"""Two checkouts on one port: only a process running from this checkout counts as ours.

A second clone at the same commit answers ``/healthz`` and ``/api/version`` exactly like this one,
so the restart check and the webapp adoption both have to ask which tree the answering process
runs from. The servers here are real processes started with another checkout as their working
directory, which is how the tray starts a webapp.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Iterator, List, Tuple

import psutil
import pytest

from app.webapp.manager import PROJECT_ROOT, WebappManager, WebappManagerConfig
from src.launching import process_checkout, restart_check
from src.subprocess_flags import NO_WINDOW

HEAD = "86224f1b"

_SERVER = """
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"git_sha": sys.argv[2], "pid": os.getpid()}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass

srv = HTTPServer(("127.0.0.1", int(sys.argv[1])), H)
print(os.getpid(), flush=True)
srv.serve_forever()
"""


@pytest.fixture
def serve(tmp_path: Path) -> Iterator:
    """``serve(cwd)`` starts a webapp stand-in in ``cwd``; returns ``(port, pid)``."""
    script = tmp_path / "fake_webapp.py"
    script.write_text(_SERVER, encoding="utf-8")
    procs: List["subprocess.Popen[str]"] = []

    def _start(cwd: Path) -> Tuple[int, int]:
        cwd.mkdir(parents=True, exist_ok=True)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        proc = subprocess.Popen(
            [sys.executable, str(script), str(port), HEAD],
            cwd=str(cwd), stdout=subprocess.PIPE, text=True, creationflags=NO_WINDOW,
        )
        procs.append(proc)
        assert proc.stdout is not None
        return port, int(proc.stdout.readline())

    yield _start
    for proc in procs:
        proc.kill()
        proc.wait(timeout=10)


class TestPortOwner:
    def test_names_the_other_checkout_and_recognises_this_one(self, tmp_path, serve, scan_reason) -> None:
        mine, other = tmp_path / "mine", tmp_path / "other"
        mine.mkdir()
        their_port, their_pid = serve(other)
        our_port, _ = serve(mine)

        theirs = process_checkout.port_owner(their_port, mine)
        assert theirs.state == process_checkout.FOREIGN, scan_reason()
        assert their_pid in theirs.pids and process_checkout.same_checkout(theirs.checkout, other)
        assert process_checkout.port_owner(our_port, mine).state == process_checkout.OURS, scan_reason()

    def test_an_unreadable_owner_is_unknown_never_ours(self, tmp_path) -> None:
        owner = process_checkout.port_owner(
            1, tmp_path, pids_of=lambda _p: [4242], checkout_of=lambda _pid: None
        )
        assert owner.state == process_checkout.UNKNOWN
        assert process_checkout.port_owner(1, tmp_path, pids_of=lambda _p: None).state == process_checkout.UNKNOWN


class TestRestartCheck:
    def test_a_new_pid_at_head_from_another_checkout_fails(self, tmp_path, serve, scan_reason) -> None:
        mine, other = tmp_path / "mine", tmp_path / "other"
        mine.mkdir()
        port, pid = serve(other)
        ok, reason = restart_check.decide({"pid": None}, restart_check.fetch_version(port), HEAD, root=mine)
        assert not ok
        assert f"pid {pid} runs from another checkout" in reason and str(other) in reason, scan_reason()

    def test_the_same_answer_from_this_checkout_passes(self, tmp_path, serve, scan_reason) -> None:
        mine = tmp_path / "mine"
        port, pid = serve(mine)
        ok, reason = restart_check.decide({"pid": None}, restart_check.fetch_version(port), HEAD, root=mine)
        assert ok, f"{reason}\n{scan_reason()}"
        assert f"pid {pid}" in reason and str(mine.resolve()) in reason


class TestAdoption:
    def _manager(self, port: int) -> WebappManager:
        return WebappManager(WebappManagerConfig(host="127.0.0.1", port=port, startup_timeout_seconds=2.0))

    def _adopts(self, port: int, scan_reason: Callable[[], str]) -> bool:
        """Whether the manager adopted the webapp on ``port``; a refusal fails with the scan's reason."""
        try:
            return self._manager(port).start(wait=False).running
        except RuntimeError as exc:
            pytest.fail(f"{exc}\n{scan_reason()}")

    def test_another_checkouts_webapp_is_refused_not_adopted(
        self, tmp_path, serve, monkeypatch, scan_reason
    ) -> None:
        import app.webapp.manager as manager_mod

        port, pid = serve(tmp_path / "other")
        spawned = []
        # The manager's Popen alone: the listener scan spawns a command too.
        stub = SimpleNamespace(**{**vars(subprocess), "Popen": lambda *a, **k: spawned.append(a)})
        monkeypatch.setattr(manager_mod, "subprocess", stub)
        with pytest.raises(RuntimeError) as exc:
            self._manager(port).start(wait=False)
        message = str(exc.value)
        assert f"pid {pid} from another checkout" in message and "not adopted" in message, scan_reason()
        assert "--replace-other-checkout" in message
        assert not spawned

    def test_a_listener_on_another_address_does_not_block_adoption(self, tmp_path, serve, scan_reason) -> None:
        # Tailscale listens on the same port number on the tailnet addresses only.
        host = next(
            (a.address for addrs in psutil.net_if_addrs().values() for a in addrs
             if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254."))),
            None,
        )
        if host is None:
            pytest.skip("no non-loopback IPv4 address on this machine")
        port, _pid = serve(PROJECT_ROOT)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        bind = (
            "import os, socket, sys, time\n"
            "s = socket.socket(); s.bind((sys.argv[1], int(sys.argv[2]))); s.listen(1)\n"
            "print(os.getpid(), flush=True); time.sleep(60)\n"
        )
        other = subprocess.Popen(
            [sys.executable, "-c", bind, host, str(port)],
            cwd=str(elsewhere), stdout=subprocess.PIPE, text=True, creationflags=NO_WINDOW,
        )
        try:
            assert other.stdout is not None and int(other.stdout.readline())
            adopted = self._adopts(port, scan_reason)
        finally:
            other.kill()
            other.wait(timeout=10)
        assert adopted is True, scan_reason()

    def test_this_checkouts_webapp_is_adopted(self, serve, scan_reason) -> None:
        port, _pid = serve(PROJECT_ROOT)
        assert self._adopts(port, scan_reason) is True, scan_reason()
