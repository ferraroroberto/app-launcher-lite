"""The suite runs with the hub lookup shut (``tests/conftest.py``); this opens it
over a machine file of the test's own, never the real ``~/.fleet`` one."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import hub_endpoint as resolver


def open_hub_lookup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Clear both shutters and return the (not yet written) machine file."""
    machine_file = tmp_path / "endpoints.toml"
    monkeypatch.delenv(resolver.ENV_DETECT, raising=False)
    monkeypatch.delenv(resolver.env_var(resolver.LOCAL_LLM_HUB_LITE), raising=False)
    monkeypatch.setattr(resolver, "endpoints_path", lambda: machine_file)
    return machine_file
