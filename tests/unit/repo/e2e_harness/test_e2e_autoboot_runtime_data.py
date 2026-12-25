"""A test run keeps its runtime data out of the owner's real folder.

The app mounts the usage log on ``runtime_db_path``, which falls back to the
real runtime-data folder unless this app's own variable is set. A harness that
sets any other name writes its browser traffic into the file the owner's own
visits land in, so these post through the real app rather than compare names.
"""
from __future__ import annotations

import ast
import tomllib
from pathlib import Path

import pytest

from src.runtime_data import app_dir_env_var
from tests.e2e._autoboot_env import APP_SLUG, runtime_data_env

_TESTS = Path(__file__).resolve().parent.parent.parent.parent
_CONFTEST = _TESTS / "e2e" / "fixtures" / "autoboot.py"


@pytest.mark.parametrize("spawned", [False, True], ids=["pytest process", "e2e autoboot webapp"])
def test_a_test_run_writes_no_usage_event_into_the_real_data_dir(
    spawned: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
) -> None:
    stand_in = tmp_path / "real-root"  # where an unisolated write lands, in place of the real root
    monkeypatch.setenv("FLEET_DATA_ROOT", str(stand_in))
    if spawned:
        for name, value in runtime_data_env(tmp_path / "per-run").items():
            monkeypatch.setenv(name, value)
    client = request.getfixturevalue("webapp_client")[0]  # built after the env, like a boot

    posted = client.post("/api/usage/events", json={
        "session_id": "0" * 32, "device_class": "desktop", "os_class": "windows",
        "events": [{"kind": "session_start"}],
    })

    assert posted.json() == {"accepted": 1, "rejected": 0}
    assert list(stand_in.rglob("*.sqlite3")) == []
    if spawned:
        assert (tmp_path / "per-run" / "usage.sqlite3").is_file()


def test_the_clean_tree_boot_sets_the_variable_the_app_reads() -> None:
    fleet = tomllib.loads((_TESTS.parent / ".fleet.toml").read_text(encoding="utf-8"))
    assert fleet["clean_tree_ratchet"]["data_dir_env"] == app_dir_env_var(APP_SLUG)


def _webapp_extra_env_calls() -> list[str]:
    """Source of every ``extra_env`` dict handed to ``_spawn`` for uvicorn."""
    tree = ast.parse(_CONFTEST.read_text(encoding="utf-8"))
    spawn_webapp = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_spawn_webapp"
    )
    return [
        ast.unparse(kw.value)
        for call in ast.walk(spawn_webapp)
        if isinstance(call, ast.Call)
        for kw in call.keywords
        if kw.arg == "extra_env"
    ]


def test_autoboot_webapp_spawn_applies_the_runtime_data_env() -> None:
    envs = _webapp_extra_env_calls()
    assert len(envs) == 1, "expected exactly one extra_env in _spawn_webapp"
    assert "runtime_data_env(" in envs[0], (
        "the autoboot webapp is spawned without the runtime-data override; "
        "its usage log would land in the owner's real store"
    )
