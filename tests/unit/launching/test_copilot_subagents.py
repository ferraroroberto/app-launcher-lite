"""One sub-agent model, written into every listed sub-agent in Copilot's settings."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.launching import copilot_subagents as cs

# The suite-wide fixture replaces `cs.sync`; these tests exercise the real one.
_sync = cs.sync


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A scratch Copilot home and Lite state folder: never the owner's real ones."""
    root = tmp_path / "copilot-home"
    root.mkdir()
    monkeypatch.setenv("COPILOT_HOME", str(root))
    monkeypatch.setenv("COPILOT_HOOKS_STATE_DIR", str(tmp_path / "state"))
    return root


@pytest.fixture
def pkg(tmp_path) -> Path:
    """A CLI package tree as Copilot unpacks it, two versions, the newest with its built-ins."""
    root = tmp_path / "pkg"
    old = root / "win32-x64" / "1.0.9" / "definitions"
    new = root / "win32-x64" / "1.0.129" / "definitions"
    for folder, names in ((old, ("stale",)), (new, ("explore", "research", "rubber-duck"))):
        folder.mkdir(parents=True)
        for name in names:
            (folder / f"{name}.agent.yaml").write_text(f"name: {name}\n", encoding="utf-8")
    (new / "sidekick").mkdir()
    return root


def _settings(home: Path) -> dict:
    return json.loads((home / "settings.json").read_text(encoding="utf-8"))


def _write(home: Path, doc: dict) -> None:
    (home / "settings.json").write_text(json.dumps(doc), encoding="utf-8")


def _models(home: Path) -> dict:
    return {n: e.get("model") for n, e in _settings(home)["subagents"]["agents"].items()}


def test_every_listed_subagent_gets_the_model_and_other_keys_stay(home, pkg, tmp_path):
    _write(home, {"model": "parent", "footer": {"showQuota": True},
                  "subagents": {"maxDepth": 2, "agents": {"explore": {"model": "old", "effortLevel": "low"},
                                                          "mine": {"contextTier": "default"}}}})
    (home / "agents").mkdir()
    (home / "agents" / "personal.agent.md").write_text("---\n", encoding="utf-8")
    repo = tmp_path / "repos" / "demo"
    (repo / ".github" / "agents").mkdir(parents=True)
    (repo / ".github" / "agents" / "data-analyst.agent.md").write_text("---\n", encoding="utf-8")

    result = _sync("cheap-1", [repo], pkg_root=pkg)

    assert result.state == "applied" and result.builtins == "found"
    assert _models(home) == {n: "cheap-1" for n in
                             ("explore", "research", "rubber-duck", "personal", "data-analyst", "mine")}
    doc = _settings(home)
    assert doc["model"] == "parent" and doc["footer"] == {"showQuota": True}
    assert doc["subagents"]["maxDepth"] == 2
    assert doc["subagents"]["agents"]["explore"]["effortLevel"] == "low"
    assert doc["subagents"]["agents"]["mine"]["contextTier"] == "default"
    bak = json.loads((home / "settings.json.bak").read_text(encoding="utf-8"))
    assert bak["subagents"]["agents"]["explore"]["model"] == "old"


def test_defaults_restore_only_what_lite_wrote(home, pkg):
    _write(home, {"subagents": {"agents": {"explore": {"model": "owner-pick"}, "research": {"model": "cheap-1"}}}})
    _sync("cheap-1", [], pkg_root=pkg)
    # The owner changes one by hand after Lite's write: turning the setting off leaves it.
    doc = _settings(home)
    doc["subagents"]["agents"]["rubber-duck"]["model"] = "hand-set"
    _write(home, doc)

    result = _sync("", [], pkg_root=pkg)

    assert result.state == "applied"
    # explore gets the owner's model back; research already ran on it before Lite, so it stays;
    # rubber-duck was changed by hand since.
    assert _models(home) == {"explore": "owner-pick", "research": "cheap-1", "rubber-duck": "hand-set"}
    assert _sync("", [], pkg_root=pkg).state == "unchanged"


def test_a_new_model_keeps_the_original_to_restore(home, pkg):
    _write(home, {"subagents": {"agents": {"explore": {"model": "owner-pick"}}}})
    _sync("cheap-1", [], pkg_root=pkg)
    _sync("cheap-2", [], pkg_root=pkg)
    assert set(_models(home).values()) == {"cheap-2"}
    _sync("", [], pkg_root=pkg)
    assert _models(home) == {"explore": "owner-pick"}


def test_inherit_is_written_as_copilots_keyword_and_restores(home, pkg):
    _write(home, {"model": "parent", "subagents": {"agents": {"explore": {"model": "owner-pick"}}}})
    assert _sync("inherit", [], pkg_root=pkg).state == "applied"
    assert set(_models(home).values()) == {"inherit"}
    # A parent model change leaves the sub-agent keys alone: Copilot resolves inherit per session.
    _write(home, {**_settings(home), "model": "other-parent"})
    assert _sync("inherit", [], pkg_root=pkg).state == "unchanged"
    _sync("", [], pkg_root=pkg)
    assert _models(home) == {"explore": "owner-pick"}


def test_a_new_subagent_is_added_on_the_next_sync(home, pkg):
    _sync("cheap-1", [], pkg_root=pkg)
    (pkg / "win32-x64" / "1.0.129" / "definitions" / "code-review.agent.yaml").write_text("x", encoding="utf-8")
    result = _sync("cheap-1", [], pkg_root=pkg)
    assert result.state == "applied" and _models(home)["code-review"] == "cheap-1"
    assert _sync("cheap-1", [], pkg_root=pkg).state == "unchanged"


def test_an_unparsable_settings_file_is_reported_and_never_overwritten(home, pkg):
    (home / "settings.json").write_text("{not json", encoding="utf-8")
    result = _sync("cheap-1", [], pkg_root=pkg)
    assert result.state == "error"
    assert result.files[0].state == "error" and "cannot read" in result.files[0].error
    assert (home / "settings.json").read_text(encoding="utf-8") == "{not json"


def test_an_unwritable_file_is_its_own_failed_state(home, pkg, monkeypatch):
    _write(home, {"model": "parent"})

    def refuse(*_a, **_k):
        raise PermissionError("locked")

    monkeypatch.setattr(cs, "atomic_write_json", refuse)
    result = _sync("cheap-1", [], pkg_root=pkg)
    assert result.state == "error"
    assert result.files[0].error == "cannot write: PermissionError"
    assert _settings(home) == {"model": "parent"}


def test_a_repo_settings_file_is_covered_and_none_is_created(home, pkg, tmp_path):
    repo_with, repo_without = tmp_path / "with", tmp_path / "without"
    (repo_with / ".github" / "copilot").mkdir(parents=True)
    (repo_with / ".github" / "copilot" / "settings.json").write_text("{}", encoding="utf-8")
    repo_without.mkdir()

    result = _sync("cheap-1", [repo_with, repo_without], pkg_root=pkg)

    assert [f.state for f in result.files] == ["applied", "applied"]
    repo_doc = json.loads((repo_with / ".github" / "copilot" / "settings.json").read_text(encoding="utf-8"))
    assert set(repo_doc["subagents"]["agents"]) == {"explore", "research", "rubber-duck"}
    assert not (repo_without / ".github").exists()


def test_builtins_not_found_is_unknown_not_complete(home, tmp_path):
    result = _sync("cheap-1", [], pkg_root=tmp_path / "no-pkg")
    assert result.builtins == "unknown"
    assert cs.last_payload()["builtins"] == "unknown"
