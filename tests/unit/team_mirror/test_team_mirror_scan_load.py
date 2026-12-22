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
    assert type(raised).__name__ in result.unknown["scanner"] and "setup.bat" in result.unknown["scanner"]


def test_a_missing_module_is_named_on_the_block_line_and_in_the_log(monkeypatch, tmp_path: Path, caplog):
    def missing(name: str):
        raise ModuleNotFoundError("No module named 'gone' at /private/path", name="gone")

    monkeypatch.setattr(scan.importlib, "import_module", missing)

    result = scan.scan([("a.md", b"text")], tmp_path, ())

    line = result.unknown["scanner"]
    assert "ModuleNotFoundError: gone" in line and "/private/path" not in line
    assert "ModuleNotFoundError: gone" in caplog.text


def test_the_scanner_loads_and_reads_without_the_gate_package(monkeypatch, tmp_path: Path):
    """An update pulls and restarts without installing the gate package, so Publish may not need it."""
    for name in list(sys.modules):
        if name.startswith(("fleet_ratchets", "src.team_mirror._vendored")):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "fleet_ratchets", None)  # any import of it now fails
    terms = tmp_path / "terms.toml"
    terms.write_text('names = ["zebrafish"]\nhandles = []\nemails = []\ndomains = []\napps = []\n', "utf-8")

    result = scan.scan([("a.md", b"a zebrafish")], tmp_path, (), term_list=str(terms))

    assert "scanner" not in result.unknown
    assert [f.rule for f in result.findings] == ["term-name"]
