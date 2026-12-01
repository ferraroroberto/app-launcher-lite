"""Static gate: a module stays under the file-size cap by being split, never by
packing its imports.

The structure ratchet counts physical lines, so a parenthesised import with
several names per line buys room under the cap without making the module any
smaller. Every multi-line import in the runtime trees lists one name per line.
"""

from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]


def _packed_imports_in(source: str) -> list[int]:
    """The line of each multi-line ``from`` import with two names on one line."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
        and node.end_lineno != node.lineno
        and len({alias.lineno for alias in node.names}) < len(node.names)
    ]


def test_no_module_packs_its_imports():
    offenders: list[str] = []
    scanned = 0
    for root in ("src", "app"):
        for path in sorted((PROJECT_ROOT / root).rglob("*.py")):
            scanned += 1
            label = path.relative_to(PROJECT_ROOT).as_posix()
            offenders += [
                f"{label}:{line}" for line in _packed_imports_in(path.read_text(encoding="utf-8"))
            ]

    assert scanned > 0, "the scan found no files"
    assert not offenders, (
        "import one name per line; split a module that is too long:\n  " + "\n  ".join(offenders)
    )


def test_the_matcher_sees_only_packed_multi_line_imports():
    assert _packed_imports_in("from a import (\n    b, c, d,\n    e,\n)\n") == [1]
    assert _packed_imports_in("from a import (\n    b,\n    c,\n)\n") == []
    assert _packed_imports_in("from a import b, c\n") == []
