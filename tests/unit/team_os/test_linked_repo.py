"""LinkedSkillRepo: the Team OS jail reaches through the engine's skill and identity links, and only those."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.team_os.linked_repo import LinkedSkillRepo
from tests._links import make_dir_link as _link

SUBDIRS = ((".github", "skills"), (".claude", "skills"))


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def engine(tmp_path: Path) -> Path:
    """An engine whose one skill and whose identity are links into a pack beside it."""
    root = tmp_path / "engine"
    pack = tmp_path / "pack"
    _write(pack / "skills" / "standup" / "SKILL.md")
    _write(pack / "skills" / "standup" / "conversations" / "2026-01-01-0900-mon.md")
    _write(pack / "skills" / "standup" / "conversations" / ".gitkeep", "")
    _write(pack / "identity" / "who.md")
    _write(tmp_path / "outside.md", "secret")
    root.mkdir()
    _link(root / ".github" / "skills" / "standup", pack / "skills" / "standup")
    _link(root / "identity", pack / "identity")
    return root


def _repo(root: Path) -> LinkedSkillRepo:
    return LinkedSkillRepo(engine=root, skill_subdirs=SUBDIRS)


def test_a_linked_skills_files_resolve_to_the_pack(engine: Path, tmp_path: Path) -> None:
    found = _repo(engine).resolve(".github/skills/standup/SKILL.md")
    assert found == (tmp_path / "pack" / "skills" / "standup" / "SKILL.md").resolve()


def test_a_linked_identity_resolves_to_the_pack(engine: Path, tmp_path: Path) -> None:
    repo = _repo(engine)
    assert repo.resolve("identity/who.md") == (tmp_path / "pack" / "identity" / "who.md").resolve()
    assert repo.identity_root() == (tmp_path / "pack" / "identity").resolve()


def test_rel_is_the_inverse_of_resolve(engine: Path) -> None:
    repo = _repo(engine)
    for rel in (".github/skills/standup/SKILL.md", "identity/who.md"):
        real = repo.resolve(rel)
        assert real is not None
        assert repo.rel(real) == str(Path(rel))


@pytest.mark.parametrize("rel", [
    ".github/skills/standup/../../../../outside.md",
    r".github/skills/standup/..\..\outside.md",
    "/etc/passwd",
    "C:/Windows/win.ini",
    "identity/../../outside.md",
])
def test_a_path_that_leaves_the_link_target_does_not_resolve(engine: Path, rel: str) -> None:
    assert _repo(engine).resolve(rel) is None


def test_a_link_inside_the_target_that_leaves_it_does_not_resolve(engine: Path, tmp_path: Path) -> None:
    _link(tmp_path / "pack" / "skills" / "standup" / "escape", tmp_path)
    assert _repo(engine).resolve(".github/skills/standup/escape/outside.md") is None


def test_a_link_the_engine_does_not_keep_under_its_skills_does_not_resolve(engine: Path, tmp_path: Path) -> None:
    _link(engine / "notes", tmp_path)
    assert _repo(engine).resolve("notes/outside.md") is None


def test_only_a_linked_skills_conversations_can_be_deleted_or_renamed(engine: Path) -> None:
    repo = _repo(engine)
    log = repo.resolve(".github/skills/standup/conversations/2026-01-01-0900-mon.md")
    keep = repo.resolve(".github/skills/standup/conversations/.gitkeep")
    skill_md = repo.resolve(".github/skills/standup/SKILL.md")
    assert log and keep and skill_md
    assert repo.is_conversation_file(log)
    assert not repo.is_conversation_file(keep)
    assert not repo.is_conversation_file(skill_md)


def test_a_checkout_with_no_links_resolves_as_the_vendored_jail_does(tmp_path: Path) -> None:
    _write(tmp_path / ".claude" / "skills" / "a" / "SKILL.md")
    _write(tmp_path / "identity" / "who.md")
    repo = _repo(tmp_path)
    assert repo.resolve(".claude/skills/a/SKILL.md") == (tmp_path / ".claude" / "skills" / "a" / "SKILL.md").resolve()
    assert repo.identity_root() == (tmp_path / "identity").resolve()
    assert repo.resolve("../x") is None
    assert repo.resolve("") is None
