"""The skill sources the Team OS tab lists, and the arguments a launch may carry.

A skill source is one folder of skills with the working folder its sessions start
in. ``skill_sources`` in the config holds them; when it is empty the one source
is made in memory from ``team_os_dir`` (both folders the engine root), so an
install that never set the list reads exactly as before and its file is never
rewritten. ``skills_dir`` is a checkout root whose ``.github/skills`` and
``.claude/skills`` hold the skills, the same meaning ``team_os_dir`` has.

A launch's ``args`` ride after ``/<skill>`` inside the quoted ``-i`` prompt of a
launch line the session host splits, so :func:`validate_args` refuses anything a
shell or the quoting could read as more than text, one message per cause.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.team_os.linked_repo import LinkedSkillRepo

# The id the migrated Team OS source carries.
DEFAULT_SOURCE_ID = "team-os"
DEFAULT_SOURCE_LABEL = "Team OS"

# A phone's groups stay a short list; the cap also bounds a hand-edited file.
MAX_SOURCES = 8
MAX_LABEL_LENGTH = 40
# One line of arguments, not a script.
MAX_ARGS_LENGTH = 300

# Safe in a URL path and in a favourites key (``<source>/<skill>``).
_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
# What a shell or the launch line's own quoting would read as syntax.
_METACHARACTERS = "&|;<>^%$`'\""
_SKILL_SUBDIRS = ((".github", "skills"), (".claude", "skills"))
_FIELDS = ("id", "label", "skills_dir", "cwd")


class SourceError(ValueError):
    """A refused skill-source write, naming the field and row the fault belongs to.

    ``field`` is ``id``, ``label``, ``skills_dir`` or ``cwd`` for a fault in one
    row and ``""`` for one about the list; ``index`` is the row's place in the
    written list, ``-1`` when no single row is at fault.
    """

    def __init__(self, message: str, field: str = "", index: int = -1) -> None:
        super().__init__(message)
        self.field = field
        self.index = index


class ArgsError(ValueError):
    """Launch arguments that were refused; the message says why."""


@dataclass(frozen=True)
class SkillSource:
    """One folder of skills and the folder its sessions start in."""

    id: str
    label: str
    skills_dir: str
    cwd: str

    @property
    def repo(self) -> LinkedSkillRepo:
        """The source's checkout as the shared library's config record, following its pack links."""
        return LinkedSkillRepo(engine=Path(self.skills_dir), skill_subdirs=_SKILL_SUBDIRS)

    def as_dict(self) -> Dict[str, str]:
        return {"id": self.id, "label": self.label, "skills_dir": self.skills_dir, "cwd": self.cwd}


def load_skill_sources(raw: Dict[str, Any]) -> List[Dict[str, str]]:
    """The saved rows: every one with all four text fields, others dropped.

    Lenient on purpose: a folder moved since it was saved keeps its row, so a
    load never deletes the owner's entry. :func:`checked_skill_sources` is the
    strict reader of a Settings write.
    """
    value = raw.get("skill_sources")
    if not isinstance(value, list):
        return []
    rows: List[Dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        row = {key: item.get(key) for key in _FIELDS}
        if all(isinstance(text, str) and text.strip() for text in row.values()):
            rows.append({key: str(text).strip() for key, text in row.items()})
    return rows


def resolve_sources(cfg: Any) -> List[SkillSource]:
    """The effective sources, first one leading: the saved list, else ``team_os_dir`` alone.

    A row repeating an earlier id is ignored, so every id the API takes names
    one source. Read from ``cfg`` at each call, never cached.
    """
    seen: set = set()
    sources: List[SkillSource] = []
    for row in load_skill_sources({"skill_sources": list(cfg.skill_sources or [])}):
        if row["id"] in seen or not _SOURCE_ID_RE.match(row["id"]):
            continue
        seen.add(row["id"])
        sources.append(SkillSource(**row))
    if sources:
        return sources
    return [SkillSource(DEFAULT_SOURCE_ID, DEFAULT_SOURCE_LABEL, cfg.team_os_dir, cfg.team_os_dir)]


def find_source(cfg: Any, source_id: Optional[str]) -> Optional[SkillSource]:
    """The source named ``source_id``; the first one when it is empty; ``None`` when unknown."""
    sources = resolve_sources(cfg)
    if not source_id:
        return sources[0]
    return next((s for s in sources if s.id == source_id), None)


def skill_key(source: SkillSource, first: SkillSource, skill_id: str) -> str:
    """What pins and the launch ledger call a skill: its folder id for the first
    source (so an existing pin and last-launched stamp keep working), and
    ``<source>/<id>`` for every other, so two sources with a skill of one name
    never share a star."""
    return skill_id if source == first else f"{source.id}/{skill_id}"


def validate_args(raw: Any) -> str:
    """``raw`` as one line of launch arguments, ``""`` for none; an :class:`ArgsError` otherwise."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ArgsError("arguments must be text")
    if "\n" in raw or "\r" in raw:
        raise ArgsError("arguments must be one line, with no line break")
    text = raw.strip()
    if len(text) > MAX_ARGS_LENGTH:
        raise ArgsError(f"arguments are at most {MAX_ARGS_LENGTH} characters, this has {len(text)}")
    for char in text:
        if char in _METACHARACTERS:
            raise ArgsError(f"arguments cannot contain {char!r}: a shell would read it as syntax")
        if ord(char) < 32 or ord(char) == 127:
            raise ArgsError("arguments cannot contain a control character")
    return text


def checked_skill_sources(value: Any) -> List[Dict[str, str]]:
    """``value`` as a clean source list, or a :class:`SourceError` naming the fault.

    Both folders must exist now, which is checked on a write and not on a load,
    where a folder gone since it was saved must not take the file down.
    """
    if not isinstance(value, list):
        raise SourceError("skill_sources must be a list")
    if len(value) > MAX_SOURCES:
        raise SourceError(f"at most {MAX_SOURCES} skill sources")
    rows: List[Dict[str, str]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise SourceError("each skill source must be an object")
        rows.append(_checked_source(item, index))
    for field in ("id", "label"):
        seen: set = set()
        for index, row in enumerate(rows):
            key = row[field].casefold()
            if key in seen:
                raise SourceError(f"{row[field]}: that {field} is already used", field, index)
            seen.add(key)
    return rows


def _checked_source(item: Dict[str, Any], index: int) -> Dict[str, str]:
    label = " ".join(str(item.get("label") or "").split())
    if not label:
        raise SourceError("a skill source needs a label", "label", index)
    if len(label) > MAX_LABEL_LENGTH:
        raise SourceError(f"a label is at most {MAX_LABEL_LENGTH} characters", "label", index)
    source_id = str(item.get("id") or "").strip() or _slug(label)
    if not _SOURCE_ID_RE.match(source_id):
        raise SourceError(
            f"{label}: the id must be lowercase letters, digits, - or _ (at most 40)", "id", index
        )
    row = {"id": source_id, "label": label}
    for field, what in (("skills_dir", "skills folder"), ("cwd", "working folder")):
        folder = str(item.get(field) or "").strip().strip('"').strip()
        if not folder:
            raise SourceError(f"{label}: give the {what}", field, index)
        if not Path(folder).is_dir():
            raise SourceError(f"{label}: the {what} does not exist: {folder}", field, index)
        row[field] = folder
    return {key: row[key] for key in _FIELDS}


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.casefold()).strip("-")[:40]
