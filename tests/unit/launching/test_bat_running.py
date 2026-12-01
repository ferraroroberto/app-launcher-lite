"""src.launching.bat_running: is what a bat starts already running?

The boot autostart walk uses it so a tray restart never starts a second copy
of a mini app. Real child processes carry the command lines, so the match is
proved against the process table, not a stub.
"""

from __future__ import annotations

import posixpath
import subprocess
import sys
import time
import types
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Iterator, Tuple

import pytest

from src.launching import bat_running
from src.subprocess_flags import NO_WINDOW

# Reports the interpreter's own pid once it runs, then stays up.
_SLEEP_SCRIPT = """import os, pathlib, time
tmp = pathlib.Path(__file__).with_suffix(".tmp")
tmp.write_text(str(os.getpid()))
tmp.replace(tmp.with_suffix(".pid"))
time.sleep(60)
"""


@contextmanager
def _worker(script: Path, arg: str) -> Iterator[Tuple[int, int]]:
    """Run ``script`` as ``arg``; yield (started pid, interpreter pid).

    A Windows venv ``python.exe`` is a redirector: the interpreter is its child,
    with the same arguments and cwd, so both are the running target. Elsewhere
    the two pids are one process.
    """
    script.write_text(_SLEEP_SCRIPT, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, arg], cwd=str(script.parent), creationflags=NO_WINDOW)
    try:
        ready = script.with_suffix(".pid")
        deadline = time.monotonic() + 30
        while not ready.exists():
            assert proc.poll() is None and time.monotonic() < deadline, "worker never came up"
            time.sleep(0.05)
        yield proc.pid, int(ready.read_text())
    finally:
        proc.kill()
        proc.wait(timeout=10)


@pytest.fixture
def sleeper(tmp_path: Path):
    """A live python process whose command line names ``worker.py`` by path."""
    script = tmp_path / "worker.py"
    with _worker(script, str(script)) as pids:
        yield pids


@pytest.fixture(params=[0, 1], ids=["started-met-first", "interpreter-met-first"])
def met_first(request, monkeypatch):
    """Order the real process table so a chosen one of a worker's pids is scanned first.

    The table is walked by pid, and Windows does not hand pids out in order, so
    left alone either process of a redirector pair may be the one reported.
    """

    def _order(pids: Tuple[int, int]) -> int:
        first = pids[request.param]
        real = bat_running.psutil.process_iter
        monkeypatch.setattr(
            bat_running.psutil,
            "process_iter",
            lambda *a, **k: iter(sorted(real(*a, **k), key=lambda p: p.pid != first)),
        )
        return first

    return _order


def _bat(tmp_path: Path, body: str, name: str = "mini.bat") -> Path:
    bat = tmp_path / name
    bat.write_text(body, encoding="utf-8")
    return bat


@pytest.mark.windows_only
def test_target_paths_resolve_dp0_relative_and_skip_interpreters(tmp_path: Path):
    bat = _bat(
        tmp_path,
        '@echo off\r\nstart "" pythonw "%~dp0worker.py" --flag\r\n'
        "python sub\\other.py\r\ncmd /c timeout.exe 5\r\n",
    )
    targets = bat_running.target_paths(bat)
    assert bat_running._norm(str(tmp_path / "worker.py")) in targets
    assert bat_running._norm(str(tmp_path / "sub" / "other.py")) in targets
    # An interpreter or system program says nothing about this bat.
    assert not any(t.endswith("timeout.exe") or t.endswith("pythonw.exe") for t in targets)


@pytest.fixture
def posix_paths(monkeypatch):
    """Run the module's path logic as POSIX does, where a backslash is a file-name character."""
    monkeypatch.setattr(bat_running, "os", types.SimpleNamespace(path=posixpath, sep="/"))
    monkeypatch.setattr(bat_running, "Path", PurePosixPath)


def test_a_backslash_target_resolves_under_the_bats_folder(tmp_path: Path, posix_paths):
    bat = _bat(tmp_path, "python sub\\other.py\r\n")
    expected = posixpath.normpath(posixpath.join(str(tmp_path), "sub/other.py"))
    assert expected in bat_running.target_paths(bat)


def test_a_backslash_interpreter_path_is_still_filtered_as_generic(tmp_path: Path, posix_paths):
    bat = _bat(tmp_path, "tools\\timeout.exe 5\r\ntools\\real.py\r\n")
    targets = bat_running.target_paths(bat)
    assert posixpath.normpath(posixpath.join(str(tmp_path), "tools/real.py")) in targets
    assert not any(t.endswith("timeout.exe") for t in targets)


def test_target_with_an_unresolvable_variable_is_left_out(tmp_path: Path):
    bat = _bat(tmp_path, "python %TOOLS%\\run.py\r\n")
    assert bat_running.target_paths(bat) == set()


def test_finds_a_process_running_the_script_the_bat_names(tmp_path: Path, sleeper, met_first):
    bat = _bat(tmp_path, '@echo off\r\npython "%~dp0worker.py"\r\n')
    first = met_first(sleeper)
    assert bat_running.find_running_target(bat) == first


def test_finds_a_script_named_relative_to_the_process_cwd(tmp_path: Path, met_first):
    with _worker(tmp_path / "rel_worker.py", "rel_worker.py") as pids:
        bat = _bat(tmp_path, "python rel_worker.py\r\n")
        first = met_first(pids)
        assert bat_running.find_running_target(bat) == first


def test_nothing_running_is_none(tmp_path: Path):
    bat = _bat(tmp_path, '@echo off\r\npython "%~dp0never_started_worker.py"\r\n')
    assert bat_running.find_running_target(bat) is None


def test_a_same_named_script_elsewhere_does_not_match(tmp_path: Path, sleeper):
    other = tmp_path / "other"
    other.mkdir()
    bat = _bat(other, '@echo off\r\npython "%~dp0worker.py"\r\n')
    assert bat_running.find_running_target(bat) is None


def test_an_unreadable_process_table_is_unknown_not_not_running(tmp_path: Path, monkeypatch):
    bat = _bat(tmp_path, "python worker.py\r\n")

    def _boom(*_a, **_k):
        raise OSError("no table")

    monkeypatch.setattr(bat_running.psutil, "process_iter", _boom)
    with pytest.raises(RuntimeError):
        bat_running.find_running_target(bat)


def test_missing_psutil_is_unknown(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(bat_running, "psutil", None)
    with pytest.raises(RuntimeError):
        bat_running.find_running_target(_bat(tmp_path, "echo hi\r\n"))
