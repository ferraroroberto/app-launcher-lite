"""A linked Team mirrors row has exactly one state pill, over every state.

``static/apps/team-mirror-state.js``'s ``rowState`` is pinned without a browser
by shelling out to plain Node (``tests/unit/team_mirror/team_mirror_state.test.mjs``).
Machines without Node skip cleanly.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEST_SCRIPT = _REPO_ROOT / "tests" / "unit" / "team_mirror" / "team_mirror_state.test.mjs"


def test_one_state_pill_per_row():
    result = subprocess.run(["node", str(_TEST_SCRIPT)], cwd=_REPO_ROOT, capture_output=True, text=True,
                            timeout=30, creationflags=NO_WINDOW)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
