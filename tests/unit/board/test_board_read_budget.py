"""Unit pin for the Board poll's read budget.

``board/board-read.js``'s ``budgetedJsonApi`` fails a hung Board read at its
budget rather than holding the single-flight poll forever. Pinned without a
browser by shelling out to plain Node (``tests/unit/board/board_read_budget.test.mjs``,
same pattern as ``test_card_stamp``). Machines without Node skip cleanly.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="Node.js is required"
)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_TEST_SCRIPT = _REPO_ROOT / "tests" / "unit" / "board" / "board_read_budget.test.mjs"


def test_board_read_budget():
    result = subprocess.run(
        ["node", str(_TEST_SCRIPT)],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=NO_WINDOW,
    )
    assert result.returncode == 0, (
        "Board read budget failed its Node-side pin:\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
