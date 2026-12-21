"""Whether Copilot CLI already trusts a folder, read before a lane is spawned there.

Copilot asks "Confirm folder trust" for a folder missing from `trustedFolders` in `config.json`
under the Copilot home, before it reads its first message, and `--allow-all` does not answer it. A
lane started in such a folder prints once and then waits at that dialog with nobody to answer it,
holding its worker slot while it looks alive. `dispatch` therefore refuses first.

This reads one key and nothing else: `config.json` also holds signed-in accounts, so no other
value is kept, logged or printed. It never writes; Copilot records trust itself (the Board's
**Trust this folder**, or answering the dialog once by hand).

A folder counts as trusted the way Copilot itself counts it, probed live on Copilot CLI 1.0.129
with a throwaway `COPILOT_HOME`: an entry trusts its own folder and every folder below it, matched
by whole path parts (`projects/re` does not cover `projects/repo`), case-insensitively on Windows,
with a trailing separator or forward slashes ignored, and a linked folder (a junction) matched by
the folder it points to whichever side of the comparison holds the link. Copilot records the
folder as it was started in, unresolved, so both the entry and the folder are compared as spelled
and as resolved. Answering the prompt "Yes" without "remember" writes nothing, so that folder is
asked again next launch and reads as not trusted here, as it is.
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


def _spellings(path: str | Path) -> set:
    """The path as spelled and as resolved, each normalised (case-folded on Windows)."""
    spelled = os.path.normcase(os.path.normpath(str(path)))
    try:
        resolved = os.path.normcase(os.path.realpath(str(path)))
    except (OSError, ValueError):
        return {spelled}
    return {spelled, resolved}


def _covers(entry: str, folder: str) -> bool:
    """True when `entry` is `folder` or one of its ancestors, compared by whole path parts."""
    try:
        return os.path.commonpath([entry, folder]) == entry
    except ValueError:  # different drives, or one relative and one absolute
        return False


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


def config_path(home: Optional[Path] = None) -> Path:
    """The file trust is read from: `config.json` in the Copilot home that Copilot writes to."""
    return (home or copilot_home()) / CONFIG_NAME


def trust_refusal(folder: Path, home: Optional[Path] = None) -> Optional[str]:
    """Why a lane may not start in `folder` (`folder not trusted`, `folder trust unknown`), else None.

    Every refusal names the config file it read, so a chief whose Copilot home differs from the
    one the owner's Copilot wrote to shows the mismatch. An unreadable file or key is `unknown`,
    never trusted: nothing here proves the dialog stays away."""
    config = config_path(home)
    entries, why = _read_trusted(config)
    if entries is None:
        return f"folder trust unknown ({why}; read {config})"
    if not folder.is_dir():
        return f"folder trust unknown (no folder {folder.name!r} to check; read {config})"
    wanted = _spellings(folder)
    for entry in entries:
        if isinstance(entry, str) and entry.strip() and any(
                _covers(have, want) for have in _spellings(entry.strip()) for want in wanted):
            return None
    return (f"folder not trusted ({folder.name}: no entry in {KEY} of {config} covers {folder}; Copilot would "
            f"wait at its trust prompt. Trust it once from the Board's Trust this folder, or answer the "
            f"prompt with \"Yes, and remember this folder\": a plain Yes trusts that one session only. "
            f"If you already did, that Copilot uses another Copilot home than this chief)")
