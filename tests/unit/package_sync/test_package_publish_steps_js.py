"""The words, counts and times of a release publish, in every state it can end in.

``static/apps/package-publish-steps.js`` is pinned without a browser
by shelling out to plain Node (``tests/unit/package_sync/package_publish_steps.test.mjs``).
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
_TEST_SCRIPT = _REPO_ROOT / "tests" / "unit" / "package_sync" / "package_publish_steps.test.mjs"


def test_a_publish_run_says_where_it_is():
    result = subprocess.run(["node", str(_TEST_SCRIPT)], cwd=_REPO_ROOT, capture_output=True, text=True,
                            timeout=30, creationflags=NO_WINDOW)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
