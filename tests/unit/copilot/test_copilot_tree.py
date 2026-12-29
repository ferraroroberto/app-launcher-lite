"""The Copilot side under ``copilot/``: its own unittest suite.

``copilot/`` holds Lite's hooks, chief helpers and lane skills. Its tests are
stdlib ``unittest`` modules that set up their own ``sys.path`` from their
location, so they run in child interpreters rooted at ``copilot/`` rather
than inside this pytest process.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_COPILOT = _REPO_ROOT / "copilot"
_SUITE_DIR = _COPILOT / "tests"
# The suite is about 590 tests, many of which spawn a child process, and it
# takes about 210 s in one interpreter. One child per test module, a few at a
# time, cuts that to the longest module plus the queue behind it. The cap is a
# few times the one-interpreter time so a loaded box passes, and a hung child
# still fails the gate within it.
_SUITE_TIMEOUT_S = 900
_CHILDREN_AT_ONCE = 4
_RAN = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)


def _test_modules() -> list[Path]:
    # unittest's own default pattern, so a module is picked up exactly when
    # `unittest discover -s tests` would have picked it up.
    return sorted(_SUITE_DIR.rglob("test*.py"))


def _run_module(module: Path, home: Path) -> tuple[Path, int, str, int]:
    """Run one test module in its own interpreter and its own Copilot home."""
    # -B and PYTHONDONTWRITEBYTECODE keep __pycache__ out of the copilot/ code folders.
    # The live-state guard does not reach a child, so a test there that sets no state folder gets this temp one.
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "COPILOT_HOME": str(home)}
    env.pop("COPILOT_HOOKS_STATE_DIR", None)
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", module.name],
            cwd=_COPILOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_SUITE_TIMEOUT_S,
            creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        return module, -1, f"timed out after {exc.timeout} s", 0
    ran = _RAN.search(proc.stderr)
    return module, proc.returncode, proc.stdout[-2000:] + proc.stderr[-4000:], int(ran.group(1)) if ran else 0


@pytest.mark.windows_only
def test_the_copilot_suite_passes(tmp_path: Path) -> None:
    modules = _test_modules()
    assert modules, "no Copilot test module found under copilot/tests"
    with ThreadPoolExecutor(max_workers=_CHILDREN_AT_ONCE) as pool:
        results = list(
            pool.map(lambda item: _run_module(item[1], tmp_path / f"copilot-home-{item[0]}"), enumerate(modules))
        )
    failed = [(module, output) for module, code, output, _ in results if code != 0]
    assert not failed, "\n".join(f"== {module.relative_to(_SUITE_DIR)}\n{output}" for module, output in failed)
    # A module that ran nothing (a bad pattern, an import that skipped itself) is not a pass.
    silent = [module.name for module, _, _, ran in results if ran == 0]
    assert not silent, f"these Copilot test modules ran no tests: {silent}"


pytestmark = pytest.mark.timeout(_SUITE_TIMEOUT_S + 30)
