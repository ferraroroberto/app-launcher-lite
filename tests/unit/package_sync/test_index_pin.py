"""A registry pin (``package==X.Y.Z``): listed, moved alone, and never moved without a way to install it.

pip is faked; git, the gate, the branch and the merge run for real on throwaway repos.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List

import pytest

from src.package_sync import listing, pins, provenance
from src.package_sync import move as move_mod
from src.package_sync.move import Context, move
from tests._git_helper import GIT_HEAVY, git
from tests._package_sync_repos import (
    PIN,
    PKG,
    isolate_git,
    make_repo,
    make_source,
    row_of,
)

REGISTRY = "global.extra-index-url='https://gitlab.example.com/api/v4/projects/1/packages/pypi/simple'\n"
VERSIONS = ["1.0.0", "1.0.1"]


@pytest.mark.parametrize("line, spec", [
    ("fleet-ratchets==1.0.0", "fleet-ratchets==1.0.0"),
    ("fleet_ratchets == 1.0.0  # the gate's", "fleet_ratchets == 1.0.0"),
    ('fleet-ratchets==1.0.0 ; python_version >= "3.11"  # c', 'fleet-ratchets==1.0.0 ; python_version >= "3.11"'),
])
def test_a_registry_pin_is_read_and_only_its_version_moves(line, spec):
    text = f"requests>=2\n{line}\nother==1.0.0\n"
    assert pins.pinned(PKG, text) == "1.0.0" and pins.pin_line(PKG, text) == 2
    assert pins.pin_spec(PKG, text) == spec and not pins.pin_hashed(PKG, text)
    assert pins.repin(PKG, text, "1.0.1") == text.replace(line, line.replace("1.0.0", "1.0.1"))


@pytest.mark.parametrize("line", ["fleet-ratchets>=1.0.0", "fleet-ratchets==1.0.0.post1", "fleet-ratchets==1.0.*",
                                  "# fleet-ratchets==1.0.0"])
def test_anything_but_an_exact_version_is_no_pin(line):
    assert pins.pinned(PKG, line + "\n") is None


@pytest.mark.parametrize("line", ["fleet-ratchets==1.0.0 \\\n    --hash=sha256:aa",
                                  "fleet-ratchets==1.0.0 ; os_name == 'nt' --hash=sha256:aa"])
def test_a_hash_is_seen_on_the_pin_or_its_continuation(line):
    assert pins.pin_hashed(PKG, line + "\n")


@pytest.mark.parametrize("origin, note", [
    ("gitlab", ""), ("github", "but the pin line names: a package index"),
])
def test_a_registry_pin_agrees_with_a_gitlab_owner(origin, note):
    assert provenance.source_note(origin, "fleet-ratchets==1.0.0", "gitlab.com") == note


def _registry_repo(tmp_path: Path, monkeypatch, line: str = "fleet-ratchets==1.0.0") -> Path:
    isolate_git(tmp_path, monkeypatch)
    repo = make_repo(tmp_path, make_source(tmp_path, VERSIONS))
    req = repo / "requirements.txt"
    req.write_text(req.read_text(encoding="utf-8").replace(PIN.format(v="1.0.0"), line), encoding="utf-8")
    git(repo, "commit", "-q", "-am", "registry pin")
    git(repo, "push", "-q", "origin", "main")
    py = move_mod.venv_python(repo)
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    return repo


def _fake_pip(monkeypatch, config: str, install_says: str = "") -> List[str]:
    """pip answers ``config list`` with ``config``; an install fails with ``install_says`` when given."""
    installed: List[str] = []
    real = move_mod.run_command

    def run(argv, cwd, timeout, log, ctx, extra_env=None):
        if list(argv[1:4]) == ["-m", "pip", "config"]:
            return 0, config
        if list(argv[1:4]) == ["-m", "pip", "install"]:
            installed.append(argv[-1])
            return (1, install_says) if install_says else (0, "")
        return real(argv, cwd, timeout, log, ctx, extra_env)

    monkeypatch.setattr(move_mod, "run_command", run)
    return installed


def _move(repo: Path, tmp_path: Path):
    ctx = Context(sessions=lambda: [], processes=lambda: [], journal_file=tmp_path / "j.jsonl",
                  log_dir=tmp_path / "logs")
    return move(row_of(repo), "1.0.1", VERSIONS, ctx)


@GIT_HEAVY
def test_a_registry_pin_moves_alone_and_installs_by_version(tmp_path, monkeypatch):
    repo = _registry_repo(tmp_path, monkeypatch)
    before = git(repo, "show", "main:requirements.txt")
    installed = _fake_pip(monkeypatch, REGISTRY)
    res = _move(repo, tmp_path)
    assert res.outcome == "merged", res.reason
    assert installed == ["fleet-ratchets==1.0.1"]
    assert git(repo, "show", "main:requirements.txt") == before.replace("==1.0.0", "==1.0.1")


@GIT_HEAVY
@pytest.mark.parametrize("config, line, outcome, words", [
    ("", "fleet-ratchets==1.0.0", "failed", "no package index"),
    (REGISTRY, "fleet-ratchets==1.0.0 \\\n    --hash=sha256:aa", "skipped", "--hash"),
])
def test_a_registry_pin_that_cannot_be_installed_changes_nothing(tmp_path, monkeypatch, config, line, outcome, words):
    repo = _registry_repo(tmp_path, monkeypatch, line)
    head = git(repo, "rev-parse", "main")
    installed = _fake_pip(monkeypatch, config)
    res = _move(repo, tmp_path)
    assert res.outcome == outcome and words in res.reason and not res.branch
    assert installed == [] and git(repo, "rev-parse", "main") == head


@GIT_HEAVY
def test_a_version_the_index_does_not_serve_is_a_failure(tmp_path, monkeypatch):
    repo = _registry_repo(tmp_path, monkeypatch)
    _fake_pip(monkeypatch, REGISTRY, "ERROR: No matching distribution found for fleet-ratchets==1.0.1")
    res = _move(repo, tmp_path)
    assert res.outcome == "failed" and "No matching distribution found" in res.reason
    assert git(repo, "show", "main:requirements.txt").count("==1.0.0") == 1


@GIT_HEAVY
def test_a_registry_pin_has_a_row_with_its_installed_release(tmp_path, monkeypatch):
    repo = _registry_repo(tmp_path, monkeypatch)
    windows = sys.platform == "win32"
    site = repo / ".venv" / ("Lib/site-packages" if windows else "lib/python3.12/site-packages")
    (site / "fleet_ratchets-1.0.0.dist-info").mkdir(parents=True)
    row = listing.listing([row_of(repo)], tmp_path, {}, "", "gitlab.com", True)["repos"][0]
    assert (row["pinned"], row["installed"], row["state"], row["pin_line"]) == ("1.0.0", "1.0.0", "behind", 2)
