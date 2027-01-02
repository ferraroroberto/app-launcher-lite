"""Which of the chief's questions the Board already answered.

The answer sheet sends one message to the chief, and the chief removes the
items it has taken by rewriting its plan. Until it does, every device shows
the sent items "answered, waiting for the chief" and no second answer to them
is sent. The marks live here, once per machine.

Store: ``webapp/chief-answered.json``, gitignored, atomically replaced: the
launcher's own runtime state, beside :mod:`src.chief.pointer`'s sidecar. The
app never writes the chief's plan file; this is a separate record.

Shape: ``{"marks": {<item key>: {"ask", "plan", "job"}}}``, oldest first. An
item's key is the chief's own ``id``, else its position in the chief's list
(the sheet's ``itemKey``). The chief rewrites its plan for many unrelated
reasons, so a mark on an id holds whatever ``updated_at`` does. ``ask``
identifies the one asking (the plan writer reissues a removed ``q<N>`` id), so
a question asked again is open. A position names nothing across rewrites, so an
id-less item's mark holds only on the plan version it was made on (``plan``).
``job`` is the Board answer job that claimed it, released if its send fails.

Degradation contract: a missing or corrupt file reads as no marks, never an
exception. A failed write raises :class:`OSError` to the caller.

How many questions still wait is counted here too, for the Board tab's
badge on every tab: :func:`unanswered_count` applies :func:`item_key`, the
Python twin of ``chief-keys.js``'s ``itemKey``. Both sides are pinned to one
shared fixture (``tests/fixtures/chief_question_keys.json``).
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.chief.planning import plan as chief_plan
from src.clients import gitlab

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]

# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
CHIEF_ANSWERED_FILE = PROJECT_ROOT / "webapp" / "chief-answered.json"

# A plan holds a handful of questions; these bound what one request can send
# and how many marks the file keeps.
MAX_IDS = 50
MAX_ID_LEN = 200
MAX_MARKS = 200

# Two devices answering at once must not both claim one question.
_lock = threading.Lock()


def clean_ids(value: Any) -> Optional[List[str]]:
    """``value`` as a list of item keys, or ``None`` when it isn't a list of
    strings. Blank and duplicate keys drop; the list is capped at
    :data:`MAX_IDS` keys of :data:`MAX_ID_LEN` characters."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    ids: List[str] = []
    for raw in value:
        key = raw.strip()[:MAX_ID_LEN]
        if key and key not in ids:
            ids.append(key)
    return ids[:MAX_IDS]


def _read(path: Path) -> Dict[str, Dict[str, str]]:
    raw = read_json_or(path, {}, "chief answered marks", expect=dict)
    marks = raw.get("marks")
    if not isinstance(marks, dict):
        return {}
    return {k: v for k, v in marks.items() if isinstance(v, dict)}


def _write(path: Path, marks: Dict[str, Dict[str, str]]) -> None:
    runtime_files.make_dirs(path.parent)
    atomic_write_json(path, {"marks": dict(list(marks.items())[-MAX_MARKS:])})


def item_key(item: Mapping[str, Any], index: int) -> str:
    """A question's key: the chief's own ``id``, else its position in the
    file's list (``position``, set when the read left a question out). The same
    rule as ``chief-keys.js``'s ``itemKey``."""
    return str(item.get("id") or "") or str(item.get("position", index))


def _ask(item: Mapping[str, Any]) -> str:
    """What tells one asking of a question from another under the same key."""
    names = ("asked_ts", "asked_at", "ref", "question", "text")
    return json.dumps([str(item.get(name) or "") for name in names])


def _waiting(plan: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    if plan.get("state") != "ok":
        return {}
    return {item_key(item, i): item for i, item in enumerate(plan.get("waiting_on_owner") or [])}


def _holds(mark: Mapping[str, str], item: Mapping[str, Any], version: str) -> bool:
    """Whether ``mark`` is the answer to ``item`` as plan ``version`` asks it."""
    return mark.get("ask") == _ask(item) and bool(item.get("id") or mark.get("plan") == version)


def read_answered(plan: Mapping[str, Any], path: Optional[Path] = None) -> List[str]:
    """The keys of the plan's waiting questions that a device already answered."""
    waiting = _waiting(plan)
    if not waiting:
        return []
    marks = _read(Path(path or CHIEF_ANSWERED_FILE))
    version = str(plan.get("updated_at") or "")
    return [key for key, item in waiting.items() if key in marks and _holds(marks[key], item, version)]


def claim(
    plan: Mapping[str, Any], ids: List[str], sheet_version: str, job: str = "",
    path: Optional[Path] = None,
) -> Tuple[List[str], List[str]]:
    """Mark ``ids``, about to be sent from a sheet of plan ``sheet_version``,
    as answered: ``(claimed, already_answered)``.

    All or nothing: one already-answered id claims none, since the sheet's one
    message carries every answer. An id is already answered when its mark holds
    for the question as asked now, or when the sheet is no newer than the mark
    (it still shows a question answered since). ``job``'s own marks never refuse
    it, so a retry or a restart claims again.

    Only a question the plan is waiting on, and the sheet can have shown, is
    marked. Raises :class:`OSError` when the file can't be written.
    """
    target = Path(path or CHIEF_ANSWERED_FILE)
    waiting = _waiting(plan)
    version = str(plan.get("updated_at") or "")
    with _lock:
        marks = _read(target)
        refused = []
        for key in ids:
            mark = marks.get(key)
            if mark is None or (job and mark.get("job") == job):
                continue
            item = waiting.get(key)
            answered = item is not None and _holds(mark, item, version)
            if not key.isdigit():
                answered = answered or bool(sheet_version) and sheet_version <= str(mark.get("plan") or "")
            if answered:
                refused.append(key)
        if refused:
            logger.info("ℹ️ chief answers refused, already answered: %s", ", ".join(refused))
            return [], refused
        claimed = []
        for key in ids:
            item = waiting.get(key)
            if item is None or (key.isdigit() and sheet_version != version):
                continue
            # Asked after the sheet was read: the answer is for an earlier question.
            if sheet_version and str(item.get("asked_ts") or "") > sheet_version:
                continue
            marks.pop(key, None)
            marks[key] = {"ask": _ask(item), "plan": version, "job": job}
            claimed.append(key)
        if claimed:
            _write(target, marks)
    logger.info("ℹ️ chief answers claimed: %d of %d on plan %s",
                len(claimed), len(ids), version or "(no updated_at)")
    return claimed, []


def release(job: str, path: Optional[Path] = None) -> None:
    """Drop the marks ``job`` claimed: its message did not reach the chief.

    Raises :class:`OSError` when the file can't be written.
    """
    target = Path(path or CHIEF_ANSWERED_FILE)
    with _lock:
        marks = _read(target)
        kept = {k: v for k, v in marks.items() if v.get("job") != job}
        if len(kept) == len(marks):
            return
        _write(target, kept)
    logger.info("ℹ️ chief answers released: %d, job %s did not send", len(marks) - len(kept), job[:8])


def read_plan_with_answers(
    plan_file: Path, github_owner: str = "", gitlab_host: str = ""
) -> Dict[str, Any]:
    """The chief's plan as :func:`src.chief.planning.plan.read_chief_plan` reads it,
    limited to the repos of the group ``github_owner``; an
    ``ok`` plan also carries ``answered``, the keys of its questions any device
    already answered."""
    plan = chief_plan.read_chief_plan(
        plan_file, github_owner, gitlab_host, gitlab.membership(github_owner, gitlab_host))
    if plan["state"] == "ok":
        plan["answered"] = read_answered(plan)
    return plan


def unanswered_count(plan: Mapping[str, Any]) -> Optional[int]:
    """How many of the plan's questions no device has answered yet, fleet-wide.

    ``None`` when the plan can't be read: unknown, never zero. A plan with
    nothing in it (``empty``) has no questions.
    """
    state = plan.get("state")
    if state == "empty":
        return 0
    if state != "ok":
        return None
    answered = set(plan.get("answered") or [])
    return sum(
        1 for index, item in enumerate(plan.get("waiting_on_owner") or [])
        if item_key(item, index) not in answered
    )
