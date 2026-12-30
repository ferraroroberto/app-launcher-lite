"""A skill's conversation history: the captures its ``conversations/`` folder holds.

The capture pipeline writes one markdown capture per conversation (and, when it
indexes, a ``conversations/index.json`` digest beside them); this module only
reads what it left. Every capture is opened through the shared library's
``"copilot"`` history source, so which conversation a capture is, and whether
Copilot can still resume it, come from its identity header and Copilot's own
session folder, never from the file name or the request. A capture whose
identity is not proven is listed as readable only, with the library's reason.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Collection, Dict, List, Mapping, Optional

from src._json_io import read_json_or
from src.chief.copilot_state import copilot_home
from src.skill_repo import copilot_history  # noqa: F401  (registers the "copilot" source)
from src.skill_repo.history import open_source
from src.skill_repo.links import is_link
from src.skill_repo.roots import skill_file

logger = logging.getLogger(__name__)

CONVERSATIONS_DIR = "conversations"
ARCHIVE_DIR = "archive"
INDEX_NAME = "index.json"
# Each capture is read for its header and, to search it, its body, so a skill with
# years of captures lists its newest and says the rest were left out.
MAX_CONVERSATIONS = 100
MAX_INDEX_BYTES = 1024 * 1024
MAX_QUERY_CHARS = 100
_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-\d{4})?-")
_DIGEST_FIELDS = ("title", "topic", "summary")


def session_state_dir() -> Path:
    """Where Copilot keeps one folder per session on this PC."""
    return copilot_home() / "session-state"


def capture_files(skill_dir: Path, strict: bool = False) -> Optional[List[Path]]:
    """Every capture of the skill, newest name first; ``None`` when it has no readable folder.

    A folder that cannot be listed is skipped, or raises ``OSError`` when ``strict``.
    """
    folder = skill_file(skill_dir, CONVERSATIONS_DIR)
    if folder is None or not folder.is_dir():
        return None
    found: List[Path] = []
    for base in (folder, folder / ARCHIVE_DIR):
        if is_link(base):
            continue
        try:
            entries = list(base.iterdir())
        except OSError as exc:
            if strict and not isinstance(exc, FileNotFoundError):
                raise
            continue
        found.extend(
            p for p in entries
            if p.suffix.lower() == ".md" and p.name != "index.md" and not is_link(p) and p.is_file()
        )
    found.sort(key=lambda p: p.name, reverse=True)
    return found


def _digest_rows(skill_dir: Path) -> Dict[str, Dict[str, Any]]:
    """The pipeline's digest rows by capture file name; empty when it wrote none."""
    index = skill_file(skill_dir, CONVERSATIONS_DIR, INDEX_NAME)
    if index is None:
        return {}
    try:
        if index.stat().st_size > MAX_INDEX_BYTES:
            logger.warning("⚠️ team os conversation index is over %d bytes; ignored", MAX_INDEX_BYTES)
            return {}
    except OSError:
        return {}
    rows = read_json_or(index, [], "team os conversation index", expect=list)
    return {str(r["file"]): r for r in rows if isinstance(r, dict) and isinstance(r.get("file"), str)}


def _slug_title(name: str) -> str:
    stem = name[:-3] if name.lower().endswith(".md") else name
    return re.sub(r"[-_]+", " ", _DATE_PREFIX_RE.sub("", stem)).strip() or stem


def _digest_text(row: Dict[str, Any], key: str) -> str:
    value = row.get(key)
    return " ".join(value.split()) if isinstance(value, str) else ""


def _matches(query: str, haystacks: List[str]) -> bool:
    return any(query in text.lower() for text in haystacks if text)


def list_conversations(
    skill_dir: Path, repo_rel: Any, query: str = "", state_dir: Optional[Path] = None,
    pinned: Collection[str] = (), titles: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """The skill's conversations, newest first, each with what a resume needs.

    ``repo_rel`` maps a capture path to its page path (the file viewer's key).
    ``query`` keeps the rows whose title, topic, summary, file name or capture
    body hold it, ignoring case; a capture too large to read whole is searched
    by its digest and name only. ``titles`` are the owner's own names by
    conversation id (``src.team_os.titles``), which outrank the digest's.
    ``available`` is ``False`` when the skill has no
    ``conversations/`` folder to read, which is not the same as an empty history.
    """
    files = capture_files(skill_dir)
    if files is None:
        return {"available": False, "conversations": [], "total": 0, "truncated": False, "indexed": False}
    digests = _digest_rows(skill_dir)
    query = " ".join(query.split())[:MAX_QUERY_CHARS].lower()
    source = open_source("copilot", state_dir=state_dir if state_dir is not None else session_state_dir())
    # A pinned capture stays listed however old it is.
    shown = files[:MAX_CONVERSATIONS] + [p for p in files[MAX_CONVERSATIONS:] if p.name in pinned]
    reads = source.read(list(shown)) if shown else []
    rows: List[Dict[str, Any]] = []
    for path, read in zip(shown, reads):
        digest = digests.get(path.name, {})
        text = {key: _digest_text(digest, key) for key in _DIGEST_FIELDS}
        digest_title = text["title"] or text["topic"] or _slug_title(path.name)
        title = (titles or {}).get(str(read.get("sid") or "").lower()) or digest_title
        haystacks = [title, digest_title, text["topic"], text["summary"], path.name, read.get("body", "")]
        if query and not _matches(query, haystacks):
            continue
        try:
            stamp = path.stat().st_mtime
        except OSError:
            stamp = 0.0
        readable = bool(read.get("readable"))
        native = bool(read.get("native"))
        date = _DATE_PREFIX_RE.match(path.name)
        rows.append({
            "file": path.name,
            "path": repo_rel(path) if readable else "",
            "archived": path.parent.name == ARCHIVE_DIR,
            "title": title,
            "topic": text["topic"] if text["topic"] != digest_title else "",
            # Its identity is proven, so a name of the owner's can be kept for it.
            "titleable": bool(read.get("sid")),
            "summary": text["summary"],
            "date": date.group(1) if date else "",
            "modified": stamp,
            "readable": readable,
            "oversized": bool(read.get("oversized")),
            "resumable": native,
            "reason": "" if native else str(read.get("reason") or ""),
            "pinned": path.name in pinned,
            # Matches a live session, then dropped before the reply (live_state.mark_live).
            "sid": str(read.get("sid") or ""),
        })
    return {
        "available": True,
        "conversations": rows,
        "total": len(files),
        "truncated": len(files) > len(shown),
        "indexed": bool(digests),
    }


def resumable_session(skill_dir: Path, file_name: str, state_dir: Optional[Path] = None) -> Dict[str, str]:
    """``{"sid": ...}`` of one capture Copilot can resume, else ``{"error": <reason>}``.

    ``file_name`` is a bare name looked up in the skill's ``conversations/`` and
    ``conversations/archive/``; the id comes from that capture's own header, read
    through the library, so a request never supplies one.
    """
    if not file_name or Path(file_name).name != file_name or not file_name.lower().endswith(".md") \
            or file_name == "index.md":
        return {"error": "That is not a conversation capture."}
    folder = skill_file(skill_dir, CONVERSATIONS_DIR)
    if folder is None or not folder.is_dir():
        return {"error": "This skill has no conversations."}
    path = next(
        (c for c in (folder / file_name, folder / ARCHIVE_DIR / file_name)
         if not is_link(c) and not is_link(c.parent) and c.is_file()),
        None,
    )
    if path is None:
        return {"error": "That conversation capture is missing."}
    source = open_source("copilot", state_dir=state_dir if state_dir is not None else session_state_dir())
    read = source.read([path])[0]
    if not read.get("native"):
        return {"error": str(read.get("reason") or "This conversation cannot be resumed.")}
    return {"sid": str(read["sid"])}
