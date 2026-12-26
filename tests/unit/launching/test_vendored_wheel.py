"""The committed ``fleet-helpers`` wheel is the release asset, and installs with no network."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

from src.subprocess_flags import NO_WINDOW

REPO_ROOT = Path(__file__).resolve().parents[3]
# The release asset's digest (`gh release view helpers-v1.2.0 --json assets`), not one taken from this file.
RELEASE_SHA256 = "4e8fc8191bc5fc4775339aa763f8ea9f531c3f8869dc5cb8fb8b736673f6bd06"


def _pin() -> str:
    lines = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    return next(line for line in lines if line.startswith("fleet-helpers"))


def test_the_pinned_wheel_is_the_release_asset() -> None:
    wheel = REPO_ROOT / _pin().partition("file:./")[2]
    assert wheel.is_file(), f"the pin must name a committed wheel: {_pin()}"
    assert [p.name for p in wheel.parent.glob("*.whl")] == [wheel.name], "one wheel: drop the old release's"
    assert hashlib.sha256(wheel.read_bytes()).hexdigest() == RELEASE_SHA256


def test_the_pin_installs_with_no_network(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PIP_") and k.upper() != "NO_PROXY"}
    env.update(HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9", PIP_CONFIG_FILE=os.devnull)
    done = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--no-index", "--no-deps", "--no-cache-dir",
         "--target", str(tmp_path), _pin()],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120, creationflags=NO_WINDOW,
    )
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "fleet_helpers" / "modules" / "build_info.py").is_file()
