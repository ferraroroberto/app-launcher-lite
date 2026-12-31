"""Give a live Copilot session the name the owner set from the Coding tab menu.

The menu rename sets the launcher's own title. Copilot keeps a session's
name in its session store instead: ``name`` and ``user_named`` in the
session folder's ``workspace.yaml``, which its resume list shows. Copilot
has no rename command outside its TUI (``copilot sessions`` only imports),
and typing one into a live terminal is racy: the submit can miss, and mid-turn
it interrupts the agent. So the name is written to the store, never typed.
A live probe on Copilot CLI 1.0.122 showed a running Copilot keeps an
external ``name`` through a turn and its exit, and its resume list shows it.

Best-effort: every outcome is logged, and none of them fails the menu rename.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List

from src import agents, board, runtime_files
from src.session_view.reading import transcript_locate

logger = logging.getLogger(__name__)

NAMED = "named"
NOT_COPILOT = "not_copilot"
NO_TITLE = "no_title"
NO_FOLDER = "no_folder"
FAILED = "failed"

# ``workspace.yaml`` is ~1 KB; read bounded like every other reader of it.
_YAML_CAP_BYTES = 64 * 1024
# A top-level ``name`` plus any indented lines a long scalar wrapped onto.
_NAME_RE = re.compile(r"^name:[^\r\n]*(?:\r?\n[ \t]+[^\r\n]*)*", re.M)
_USER_NAMED_RE = re.compile(r"^user_named:[^\r\n]*", re.M)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")
# Copilot rewrites the file on its own events; on Windows a replace that
# meets its open handle fails, so a few short retries ride that out.
_REPLACE_ATTEMPTS = 3
_REPLACE_RETRY_S = 0.1


def name_session(
    session: Dict[str, Any],
    live: List[Dict[str, Any]],
    state_rows: Dict[str, Dict[str, Any]],
    title: str,
) -> str:
    """Name ``session``'s Copilot session ``title``; returns the outcome.

    An empty title (the menu clearing its override) leaves Copilot's name
    alone. The folder is the one the session's sessions-state row names,
    else its launch-window match, the lookup the session's web link uses.
    """
    sid = str(session.get("session_id") or "")[:8]
    if session.get("agent") != "copilot":
        return NOT_COPILOT
    clean = agents.short_session_name(_CONTROL_RE.sub(" ", title))
    if not clean:
        return NO_TITLE
    row_sid = board.state_sid_for_session(live, state_rows, str(session.get("session_id") or ""))
    folder = transcript_locate.copilot_folder(session, row_sid)
    if folder is None:
        logger.info("ℹ️ copilot rename %s: no Copilot session folder found, launcher title only", sid)
        return NO_FOLDER
    try:
        confirmed = write_name(folder / "workspace.yaml", clean)
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("⚠️ copilot rename %s: writing %s failed: %s", sid, folder.name[:8], exc)
        return FAILED
    if not confirmed:
        logger.warning("⚠️ copilot rename %s: %s did not keep the new name", sid, folder.name[:8])
        return FAILED
    logger.info("✅ copilot rename %s: named Copilot session %s", sid, folder.name[:8])
    return NAMED


def write_name(path: Path, name: str) -> bool:
    """Set ``name`` and ``user_named: true`` in one ``workspace.yaml``.

    Every other line stays as Copilot wrote it. The file is replaced whole
    (a temp file then a rename), so Copilot never reads it half-written.
    Returns whether a read-back shows the new name.
    """
    with path.open("rb") as fh:
        text = fh.read(_YAML_CAP_BYTES).decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    # A JSON string is a valid YAML double-quoted scalar, so any title,
    # a colon or a quote included, reads back exactly.
    name_line = f"name: {json.dumps(name, ensure_ascii=False)}"
    updated = _set_line(text, _USER_NAMED_RE, "user_named: true", newline)
    if _NAME_RE.search(updated):
        updated = _NAME_RE.sub(lambda _m: name_line, updated, count=1)
    else:
        updated = _USER_NAMED_RE.sub(lambda m: f"{name_line}{newline}{m.group(0)}", updated, count=1)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        runtime_files.save_bytes(tmp, updated.encode("utf-8"))
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                runtime_files.replace(tmp, path)
                break
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_REPLACE_RETRY_S)
    finally:
        tmp.unlink(missing_ok=True)
    with path.open("rb") as fh:
        reread = fh.read(_YAML_CAP_BYTES).decode("utf-8")
    match = _NAME_RE.search(reread)
    return match is not None and match.group(0) == name_line


def _set_line(text: str, pattern: "re.Pattern[str]", line: str, newline: str) -> str:
    """``text`` with ``pattern``'s line replaced by ``line``, or ``line`` appended."""
    if pattern.search(text):
        return pattern.sub(lambda _m: line, text, count=1)
    sep = "" if not text or text.endswith(("\n", "\r")) else newline
    return f"{text}{sep}{line}{newline}"
