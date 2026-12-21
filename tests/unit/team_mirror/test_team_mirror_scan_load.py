"""The privacy scanner's first load: other threads wait for it, and a failed one blocks."""

from __future__ import annotations

import sys
import threading
from importlib.machinery import SourceFileLoader
from pathlib import Path
from typing import List

import pytest

from src.team_mirror import scan


def test_threads_loading_the_cold_scanner_all_get_the_whole_module(monkeypatch):
    monkeypatch.delitem(sys.modules, scan._MODULE_NAME, raising=False)
    executing, release = threading.Event(), threading.Event()
    real_exec = SourceFileLoader.exec_module

    def held_exec(loader, module):
        if module.__name__ == scan._MODULE_NAME:
            executing.set()  # the entry is in sys.modules, the body has not run
            assert release.wait(timeout=30)
        real_exec(loader, module)

    monkeypatch.setattr(SourceFileLoader, "exec_module", held_exec)
    whole: List[bool] = []

    def load() -> None:
        module = scan._ratchet()
        whole.append(hasattr(module, "terms_path") and hasattr(module, "ConfigError"))

    first, *others = [threading.Thread(target=load, daemon=True) for _ in range(6)]
    first.start()
    assert executing.wait(timeout=30)
    for thread in others:
        thread.start()
    for thread in others:
        thread.join(timeout=0.2)  # a thread that does not wait for the load returns inside this
    release.set()
    for thread in (first, *others):
        thread.join(timeout=30)

    assert whole == [True] * 6


@pytest.mark.parametrize("raised", [ValueError("broken"), SystemExit(3)])
def test_a_scanner_load_that_raises_blocks(monkeypatch, tmp_path: Path, raised: BaseException):
    def broken(name: str):
        raise raised

    monkeypatch.setattr(scan.importlib, "import_module", broken)

    result = scan.scan([("a.md", b"text")], tmp_path, ())

    assert result.state == scan.UNKNOWN and list(result.unknown) == ["scanner"]
