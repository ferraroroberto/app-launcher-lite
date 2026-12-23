"""Changed files lists what a shell command removed or moved (#1334).

``rm``, ``git rm``, ``mv`` and ``git mv`` never reach an agent's edit steps, so
the fold reads them off the recorded command. Every path and id is synthetic.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.session_view.reading.changes import changed_files, file_steps
from src.session_view.reading.shell_changes import file_ops
from tests.unit.transcript._support import _tool_result, _tool_use, _write_jsonl


def _shell(tid: str, command: str, *, ok: bool = True, tool: str = "bash") -> List[Dict[str, Any]]:
    return [_tool_use(tool, {"command": command}, tid), _tool_result(tid, "ok", ok=ok)]


def _fold(tmp_path: Path, *commands: str, failed: tuple = (), present: tuple = ()) -> Dict[str, Any]:
    project = tmp_path / "proj"
    project.mkdir(exist_ok=True)
    for name in present:     # a moved file sits at its destination
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text("x\n", encoding="utf-8")
    lines: List[Dict[str, Any]] = []
    for i, command in enumerate(commands):
        lines += _shell(f"t{i}", command, ok=i not in failed)
    return changed_files(_write_jsonl(tmp_path / "t.jsonl", lines), str(project))


def test_rm_and_git_rm_list_the_file_as_deleted_via_the_command(tmp_path):
    out = _fold(tmp_path, "rm -f old.txt", "git rm src/a.py && cd docs && rm -rf b.md")
    assert {r["path"]: (r["status"], r["via"]) for r in out["files"]} == {
        "old.txt": ("D", "rm"), "src/a.py": ("D", "git rm"), "docs/b.md": ("D", "rm"),
    }
    assert out["unsure"] is False


def test_git_mv_lists_the_destination_as_renamed_from_the_source(tmp_path):
    out = _fold(tmp_path, "git mv a.py pkg/b.py", present=("pkg/b.py",))
    (row,) = out["files"]
    assert (row["path"], row["status"], row["old_path"], row["via"]) == ("pkg/b.py", "R", "a.py", "git mv")


def test_a_failed_command_and_a_file_outside_the_project_list_nothing(tmp_path):
    out = _fold(tmp_path, "rm gone.txt", "rm /tmp/scratch.txt", failed=(0,))
    assert out["files"] == [] and out["unsure"] is False


@pytest.mark.parametrize("command", ["rm *.log", "ls | xargs rm", "cd $WORK && rm x", "find . -name x -delete"])
def test_a_command_the_fold_cannot_name_says_so(tmp_path, command):
    out = _fold(tmp_path, command)
    assert out["files"] == [] and out["unsure"] is True


def test_a_command_row_opens_as_a_deleted_step_with_its_hint(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    path = _write_jsonl(tmp_path / "t.jsonl", _shell("t0", "git rm old.txt", tool="powershell"))
    key = changed_files(path, str(project))["files"][0]["key"]
    steps = file_steps(path, key, project_dir=str(project))
    assert steps is not None
    assert [(s["deleted"], s["via"]) for s in steps["steps"]] == [(True, "git rm")]


def test_parser_reads_a_windows_project_and_git_bash_paths():
    ops, unsure = file_ops("rm '/c/proj/z.txt' 2>&1; mv a b", "C:\\proj")
    assert [(o.via, o.src, o.dest) for o in ops] == [
        ("rm", "C:/proj/z.txt", None), ("mv", "C:/proj/a", "C:/proj/b")]
    assert unsure is False
