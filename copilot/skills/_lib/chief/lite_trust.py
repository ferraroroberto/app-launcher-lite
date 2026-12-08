"""Whether Copilot CLI already trusts a folder, read before a lane is spawned there.

Copilot asks "Confirm folder trust" for a folder missing from `trustedFolders` in `config.json`
under the Copilot home, before it reads its first message, and `--allow-all` does not answer it. A
lane started in such a folder prints once and then waits at that dialog with nobody to answer it,
holding its worker slot while it looks alive. `dispatch` therefore refuses first.

This reads one key and nothing else: `config.json` also holds signed-in accounts, so no other
value is kept, logged or printed. It never writes; Copilot records trust itself (the Board's
**Trust this folder**, or answering the dialog once by hand).

The match is the folder's own entry, compared as a normalised path (case-insensitive on Windows).
A trusted ancestor is not counted: Copilot's docs say trust covers the files below a folder but not
how an entry matches a subfolder, so that case is refused rather than assumed trusted.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional, Tuple

from fleet_core.hooks_state import copilot_home

CONFIG_NAME = "config.json"
KEY = "trustedFolders"
# Copilot writes whole-line `//` comments above the JSON body of this file.
_COMMENT_PREFIX = "//"


def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _read_trusted(config: Path) -> Tuple[Optional[list], str]:
    """`(entries, "")` from the `trustedFolders` key, else `(None, why)`; the why names no value."""
    try:
        text = config.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None, f"{config.name} not found in the Copilot home"
    except OSError as exc:
        return None, f"{config.name} unreadable ({type(exc).__name__})"
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(_COMMENT_PREFIX))
    try:
        doc = json.loads(body)
    except ValueError:
        return None, f"{config.name} is not JSON"
    if not isinstance(doc, dict):
        return None, f"{config.name} is not an object"
    entries = doc.get(KEY)
    if entries is None:
        # Copilot adds the key on the first remembered folder, so an absent key trusts nothing.
        return [], ""
    if not isinstance(entries, list):
        return None, f"{KEY} is not a list"
    return entries, ""


def trust_refusal(folder: Path, home: Optional[Path] = None) -> Optional[str]:
    """Why a lane may not start in `folder` (`folder not trusted`, `folder trust unknown`), else None.

    An unreadable file or key is `unknown`, never trusted: nothing here proves the dialog stays away."""
    config = (home or copilot_home()) / CONFIG_NAME
    entries, why = _read_trusted(config)
    if entries is None:
        return f"folder trust unknown ({why})"
    if not folder.is_dir():
        return f"folder trust unknown (no folder {folder.name!r} to check)"
    # Both spellings: a linked projects folder resolves to a different path than Copilot recorded.
    wanted = {_norm(folder), _norm(folder.resolve())}
    if any(isinstance(entry, str) and _norm(entry) in wanted for entry in entries):
        return None
    return (f"folder not trusted ({folder.name}: Copilot would wait at its trust prompt; trust it once from "
            f"the Board's Trust this folder or by answering the prompt with remember)")
