"""A directory link for a test, made the way the account running it can make one."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


def make_dir_link(link: Path, target: Path) -> None:
    """A symlink, or on Windows without the right to make one an NTFS junction, the link an engine really keeps."""
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except OSError:
        if sys.platform != "win32":
            pytest.skip("this account cannot create symlinks")
    import _winapi  # windows-only-exempt: reached only on win32, after a refused symlink

    _winapi.CreateJunction(str(target), str(link))
