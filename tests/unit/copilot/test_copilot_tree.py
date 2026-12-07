"""The Copilot side under ``copilot/``: its own unittest suite.

``copilot/`` holds Lite's hooks, chief helpers and lane skills. Its tests are
stdlib ``unittest`` modules that set up their own ``sys.path`` from their
location, so they run in a child interpreter rooted at ``copilot/`` rather
than inside this pytest process.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_COPILOT = _REPO_ROOT / "copilot"
# The suite is about 440 tests, many of which spawn a child process: it runs in
# about 160 s alone on this host and slower beside other lanes' gates. The cap
# is a few times the solo time so a loaded box passes, and a hung child still
# fails the gate within it.
_SUITE_TIMEOUT_S = 900


@pytest.mark.windows_only
def test_the_copilot_suite_passes(tmp_path: Path) -> None:
    # -B and PYTHONDONTWRITEBYTECODE keep __pycache__ out of the copilot/ code folders.
    # The live-state guard does not reach a child, so a test there that sets no state folder gets this temp one.
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "COPILOT_HOME": str(tmp_path / "copilot-home")}
    env.pop("COPILOT_HOOKS_STATE_DIR", None)
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
        cwd=_COPILOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_SUITE_TIMEOUT_S,
        creationflags=NO_WINDOW,
    )
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-8000:]


pytestmark = pytest.mark.timeout(_SUITE_TIMEOUT_S + 30)
