"""Unit pin for the session snapshot's pure half.

``chat/snapshot/snapshot-model.js`` decides what the downloaded file carries (messages
and questions, never tool calls or their output), names it, writes the
Terminal view's text and rewrites themed selectors. Pinned without a browser
by shelling out to plain Node (``tests/unit/static_ui/snapshot_model.test.mjs``).
Machines without Node skip cleanly.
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

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEST_SCRIPT = _REPO_ROOT / "tests" / "unit" / "static_ui" / "snapshot_model.test.mjs"


def test_snapshot_model():
    result = subprocess.run(
        ["node", str(_TEST_SCRIPT)],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        creationflags=NO_WINDOW,
    )
    assert result.returncode == 0, (
        "session snapshot model failed its Node-side pin:\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert "OK" in result.stdout
