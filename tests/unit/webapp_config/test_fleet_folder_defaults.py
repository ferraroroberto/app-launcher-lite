"""The fleet root and the team-os folder come from ``src.fleet_paths``; the old sibling derivation stays the fallback."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from src import webapp_config

SIBLING = webapp_config.PROJECT_ROOT.parent


@pytest.fixture
def blank_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """No FLEET_* variable and an empty fleet home, so nothing answers but the marker walk."""
    for name in ("FLEET_ROOT", "FLEET_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "fleet-home"
    home.mkdir()
    monkeypatch.setenv("FLEET_HOME", str(home))
    return home


def test_a_machine_with_no_answer_keeps_the_sibling_folders(blank_machine: Path):
    assert Path(webapp_config._default_projects_dir()) == SIBLING
    assert Path(webapp_config._default_team_os_dir()) == SIBLING / "team-os"


def test_fleet_root_variable_moves_both_defaults(blank_machine: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    root = tmp_path / "elsewhere"
    (root / "team-os").mkdir(parents=True)
    monkeypatch.setenv("FLEET_ROOT", str(root))
    assert Path(webapp_config._default_projects_dir()) == root
    assert Path(webapp_config._default_team_os_dir()) == root / "team-os"


def test_fleet_toml_names_the_root(blank_machine: Path, tmp_path: Path):
    root = tmp_path / "from-file"
    root.mkdir()
    (blank_machine / "fleet.toml").write_text(f'version = 1\nfleet_root = "{root.as_posix()}"\n', encoding="utf-8")
    assert Path(webapp_config._default_projects_dir()) == root


def test_an_unusable_answer_falls_back_instead_of_failing(blank_machine: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FLEET_ROOT", "relative/path")
    assert Path(webapp_config._default_projects_dir()) == SIBLING


def test_a_missing_team_os_folder_falls_back_to_the_sibling_path(blank_machine: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("FLEET_ROOT", str(tmp_path))
    assert Path(webapp_config._default_team_os_dir()) == SIBLING / "team-os"


def test_gen_icons_finds_scaffolding_through_the_fleet_root(blank_machine: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    (tmp_path / "project-scaffolding" / "scripts").mkdir(parents=True)
    monkeypatch.setenv("FLEET_ROOT", str(tmp_path))
    monkeypatch.delenv("PROJECT_SCAFFOLDING_DIR", raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))  # the script prepends to it
    spec = importlib.util.spec_from_file_location("gen_icons_probe", webapp_config.PROJECT_ROOT / "scripts" / "gen_icons.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with pytest.raises(ImportError):  # brand_gen is not in the stub scaffolding; the lookup before it is what is under test
        spec.loader.exec_module(module)
    assert module.SCAFFOLDING_DIR == tmp_path / "project-scaffolding"
