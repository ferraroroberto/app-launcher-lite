"""Folder names as the launcher and Copilot each spell them.

The session-host launches a session in the folder as the launcher was told
it, while Copilot records the folder in ``workspace.yaml`` under whichever
spelling its own process saw, so one folder can arrive under two names (a
junction and its target, as ``E:\\automation`` and ``C:\\automation`` are on a
machine that links one to the other) and a plain string comparison calls them
different.
"""

from __future__ import annotations

import os
from typing import Any


def normalize_dir(raw: Any) -> str:
    """One spelling's comparable form: forward slashes, no trailing slash,
    lower case."""
    return str(raw or "").replace("\\", "/").rstrip("/").lower()


def canonical_dir(raw: Any) -> str:
    """:func:`normalize_dir` of the folder's real location, so a junction and
    its target compare equal. A path that cannot be resolved keeps its own
    spelling."""
    text = str(raw or "")
    if not text:
        return ""
    try:
        return normalize_dir(os.path.realpath(text))
    except (OSError, ValueError):
        return normalize_dir(text)
