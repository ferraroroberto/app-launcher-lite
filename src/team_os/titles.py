"""The names the owner gave Team OS conversations.

The capture pipeline owns a conversation's digest; a name of the owner's is kept
here instead, keyed by the Copilot session id in the capture's own header, so it
holds whether the capture exists yet or not. A session renamed before its
Copilot session id is known waits under its launcher id until the webapp learns
it (``app/webapp/routers/settings/team_os_live.py``).

Store: ``webapp/team-os-titles.json``, gitignored, atomically replaced:
``{"titles": {<conversation id>: <title>},
"waiting": {<launcher session id>: {"title": <title>, "at": <epoch>}}}``.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STORE_FILE = PROJECT_ROOT / "webapp" / "team-os-titles.json"
MAX_TITLE_CHARS = 120

_lock = threading.Lock()


def clean(title: Any) -> str:
    """One line, no control characters, at most :data:`MAX_TITLE_CHARS`."""
    text = "".join(c if c.isprintable() else " " for c in str(title or ""))
    return " ".join(text.split())[:MAX_TITLE_CHARS]


def _read(path: Path) -> Dict[str, Dict[str, Any]]:
    data = read_json_or(path, {}, "team os titles", expect=dict)
    titles = data.get("titles")
    waiting = data.get("waiting")
    return {
        "titles": {str(k): v for k, v in titles.items() if isinstance(v, str) and v}
        if isinstance(titles, dict) else {},
        "waiting": {str(k): v for k, v in waiting.items() if isinstance(v, dict) and v.get("title")}
        if isinstance(waiting, dict) else {},
    }


def _write(path: Path, data: Dict[str, Dict[str, Any]]) -> bool:
    try:
        runtime_files.make_dirs(path.parent)
        atomic_write_json(path, data)
    except OSError as exc:
        logger.warning("⚠️ team os title not stored: %s", exc.__class__.__name__)
        return False
    return True


def conversation_titles(path: Optional[Path] = None) -> Dict[str, str]:
    """The owner's titles by lowercase conversation id; ``{}`` when unreadable."""
    return _read(Path(path or STORE_FILE))["titles"]


def waiting_names(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Names still waiting for a conversation id, by launcher session id."""
    return _read(Path(path or STORE_FILE))["waiting"]


def set_title(conversation: str, title: str, path: Optional[Path] = None) -> bool:
    """Name one conversation; an empty title removes the name. Whether it was saved."""
    target = Path(path or STORE_FILE)
    with _lock:
        data = _read(target)
        if title:
            data["titles"][conversation.lower()] = clean(title)
        else:
            data["titles"].pop(conversation.lower(), None)
        return _write(target, data)


def wait(session_id: str, title: str, path: Optional[Path] = None) -> None:
    """Keep ``title`` for a session with no conversation id yet; a later name replaces it."""
    target = Path(path or STORE_FILE)
    with _lock:
        data = _read(target)
        data["waiting"][session_id] = {"title": clean(title), "at": time.time()}
        _write(target, data)


def forget_waiting(session_id: str, path: Optional[Path] = None) -> None:
    """Drop a session's waiting name, if it has one."""
    target = Path(path or STORE_FILE)
    with _lock:
        data = _read(target)
        if data["waiting"].pop(session_id, None) is not None:
            _write(target, data)


def settle(session_id: str, conversation: str, path: Optional[Path] = None) -> None:
    """Give a waiting name to the conversation its session turned out to be on."""
    target = Path(path or STORE_FILE)
    with _lock:
        data = _read(target)
        entry = data["waiting"].pop(session_id, None)
        if entry is None:
            return
        data["titles"][conversation.lower()] = clean(entry["title"])
        _write(target, data)
