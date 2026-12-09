"""``src/skill_repo`` is app-launcher's library, held here byte for byte, so it must stay a copy.

``.fleet.toml`` ``[consumes.skill_repo]`` pins the digest of the source's folder; this
tree must hash to it, and it may import only the standard library, PyYAML (every
consumer already depends on it for SKILL.md frontmatter) and itself, or the copy
would not run where it lands.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from src.skill_repo.digest import tree_digest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_LIBRARY = _REPO_ROOT / "src" / "skill_repo"


def _declared_digest() -> str:
    text = (_REPO_ROOT / ".fleet.toml").read_text(encoding="utf-8")
    block = text.split("[consumes.skill_repo]", 1)[1]
    block = re.split(r"\n\[", block, maxsplit=1)[0]
    match = re.search(r'digest\s*=\s*"([0-9a-f]{64})"', block)
    assert match, "[consumes.skill_repo] has no digest"
    return match.group(1)


def test_the_library_hashes_to_the_digest_the_consumers_pin() -> None:
    assert tree_digest(_LIBRARY) == _declared_digest(), (
        "src/skill_repo no longer matches the copy pinned in .fleet.toml [consumes.skill_repo]: "
        "change it in app-launcher, then take that copy here and pin its new digest "
        "(`python -m src.skill_repo.digest`) and sha."
    )


def test_the_library_imports_only_the_standard_library_yaml_and_itself() -> None:
    stdlib = set(sys.stdlib_module_names) | {"yaml"}
    offenders = []
    for path in sorted(_LIBRARY.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names] if isinstance(node, ast.Import)
                else [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0
                else []
            )
            for name in names:
                root = name.split(".")[0]
                if root not in stdlib and not name.startswith("src.skill_repo"):
                    offenders.append(f"{path.name}: {name}")
    assert not offenders, "not vendorable, imports outside the package: " + ", ".join(offenders)
