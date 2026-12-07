"""The skill-source list: how a saved list is read, and how the effective sources are resolved."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.team_os.sources import (
    ArgsError,
    SourceError,
    checked_skill_sources,
    find_source,
    load_skill_sources,
    resolve_sources,
    skill_key,
    validate_args,
)


def _cfg(rows=(), team_os_dir="C:/stub/team"):
    return SimpleNamespace(skill_sources=list(rows), team_os_dir=team_os_dir)


def _row(source_id="toolkit", **extra):
    return {"id": source_id, "label": source_id.title(), "skills_dir": "C:/stub/skills", "cwd": "C:/stub/work", **extra}


def test_no_saved_list_is_one_source_made_from_team_os_dir():
    only = resolve_sources(_cfg())
    assert [(s.id, s.label, s.skills_dir, s.cwd) for s in only] == [
        ("team-os", "Team OS", "C:/stub/team", "C:/stub/team")
    ]


def test_a_saved_list_replaces_it_and_keeps_its_order():
    assert [s.id for s in resolve_sources(_cfg([_row("b"), _row("a")]))] == ["b", "a"]


def test_a_repeated_or_malformed_row_is_ignored_when_resolving():
    rows = [_row("a"), _row("a"), _row("Bad Id"), {"id": "x"}, "text"]
    assert [s.id for s in resolve_sources(_cfg(rows))] == ["a"]


def test_a_list_with_no_usable_row_falls_back_to_team_os_dir():
    assert [s.id for s in resolve_sources(_cfg([{"id": "x"}]))] == ["team-os"]


def test_loading_keeps_a_row_whose_folder_is_gone():
    assert load_skill_sources({"skill_sources": [_row("a")]}) == [_row("a")]


def test_loading_drops_a_row_missing_a_field_and_a_non_list():
    assert load_skill_sources({"skill_sources": [{"id": "a", "label": "A"}]}) == []
    assert load_skill_sources({"skill_sources": "nope"}) == []
    assert load_skill_sources({}) == []


def test_find_source_defaults_to_the_first_and_is_none_for_an_unknown_id():
    cfg = _cfg([_row("a"), _row("b")])
    assert find_source(cfg, "").id == "a"
    assert find_source(cfg, "b").id == "b"
    assert find_source(cfg, "c") is None


def test_the_first_source_keeps_the_plain_key_and_others_are_prefixed():
    first, second = resolve_sources(_cfg([_row("a"), _row("b")]))
    assert skill_key(first, first, "x") == "x"
    assert skill_key(second, first, "x") == "b/x"


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_empty_args_are_none(raw):
    assert validate_args(raw) == ""


def test_args_are_trimmed():
    assert validate_args("  orders  --depth 2 ") == "orders  --depth 2"


@pytest.mark.parametrize("raw", ["a\rb", "a\x00b", "a\x1bb"])
def test_a_control_character_is_refused(raw):
    with pytest.raises(ArgsError):
        validate_args(raw)


def test_checked_sources_derives_the_id_from_the_label(tmp_path):
    rows = checked_skill_sources([{"label": "Semantic Toolkit", "skills_dir": str(tmp_path), "cwd": str(tmp_path)}])
    assert rows[0]["id"] == "semantic-toolkit"


def test_checked_sources_caps_the_list(tmp_path):
    many = [{"label": f"s{i}", "skills_dir": str(tmp_path), "cwd": str(tmp_path)} for i in range(9)]
    with pytest.raises(SourceError, match="at most 8"):
        checked_skill_sources(many)


def test_checked_sources_refuses_a_file_where_a_folder_belongs(tmp_path):
    a_file = tmp_path / "f.txt"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(SourceError) as caught:
        checked_skill_sources([{"label": "A", "skills_dir": str(a_file), "cwd": str(tmp_path)}])
    assert caught.value.field == "skills_dir" and caught.value.index == 0
