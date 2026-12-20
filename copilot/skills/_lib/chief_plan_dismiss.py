"""Remove a chief question from the plan without a chief turn, and put it back on Undo.

The Board's Remove question (swipe or button) calls `dismiss_question_file`; its
Undo calls `restore_question_file`. Both go through `chief_plan.update`, the
writer's one locked read-modify-write, so the plan's format and validation stay
`chief_plan.py`'s. Format and the chief's side of it: `docs/chief-plan.md`.

A dismissed question is kept in `chief-plan-dismissed.json` beside the plan:
its row and place, for Undo, and its text, so the chief's `plan ask` / `plan
wait` of the same question writes nothing (`asked_again`). The idle-slots
question (`slots-idle`) is the one exception to that: dismissing it covers the
idle slots only while their count stays what the chief's Stop hook first saw
after the dismissal (`idle_covered`); a new count clears the record, so the
chief may ask again.

The journal records `dismissed`, not `answered`: no answer was given.

stdlib only.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief_plan  # noqa: E402
from active_issue import _iso_z, _now, state_lock, write_rows  # noqa: E402

DISMISSED_FILENAME = "chief-plan-dismissed.json"
# The record holds whichever bound is tighter. A question older than this the
# chief has long stopped asking, and the list stays a small file to read.
MAX_RECORDS = 100
MAX_AGE_DAYS = 30


class StalePlan(ValueError):
    """The plan changed since the Board read it: nothing was removed, so a re-asked
    question is never removed by a tap on its earlier copy."""


def dismissed_file(plan_path: Path) -> Path:
    """The dismissal record beside a plan file (the live one, or a test's throwaway)."""
    return plan_path.with_name(DISMISSED_FILENAME)


def _same_question(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _read(path: Path) -> List[Dict[str, Any]]:
    """The records, newest last; a missing or unreadable file is no record, never a failure:
    losing one only lets the chief ask a dismissed question again."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = doc.get("dismissed") if isinstance(doc, dict) else None
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("row"), dict)] \
        if isinstance(rows, list) else []


def _write(path: Path, rows: List[Dict[str, Any]]) -> None:
    cutoff = _iso_z(_now() - timedelta(days=MAX_AGE_DAYS))
    kept = [row for row in rows if str(row.get("at", "")) >= cutoff][-MAX_RECORDS:]
    write_rows(path, {"dismissed": kept})


def _journal() -> Optional[ModuleType]:
    """`chief/journal.py` loaded by path: `import chief` may name another package in the
    process that loads this module (the app's own tests)."""
    name = "chief_plan_dismiss_journal"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("chief") / "journal.py")
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:  # noqa: BLE001 -- a broken journal must leave the plan write alone
        sys.modules.pop(name, None)
        return None
    return module


def _log(plan_path: Path, kind: str, text: str, row: Dict[str, Any]) -> None:
    journal = _journal()
    if journal is not None:
        journal.log_transition(journal.journal_for_plan(plan_path), kind, text, row.get("ref") or None,
                               actor="board")


def dismiss_question_file(plan_path: Path, item_id: str, updated_at: str) -> Dict[str, Any]:
    """Remove the waiting question `item_id`; returns its row. Blocking.

    `updated_at` is the plan version the Board showed: a plan written since raises
    `StalePlan` and nothing changes. An id that is not waiting raises
    `chief_plan.NothingWaiting`; a plan the writer cannot parse raises ValueError.
    """
    record = dismissed_file(plan_path)
    removed: List[Dict[str, Any]] = []

    def mutate(doc: Dict[str, Any]) -> None:
        if doc["updated_at"] != updated_at:
            raise StalePlan("the chief changed the plan since it was shown; nothing was removed")
        rows = doc["waiting_on_owner"]
        at = next((i for i, row in enumerate(rows) if row.get("id") == item_id), None)
        if at is None:
            raise chief_plan.NothingWaiting(f"no waiting question has the id {item_id!r}")
        row = rows.pop(at)
        removed.append(row)
        # Kept before the plan is written: a dismissal that cannot be undone or
        # remembered must not happen at all.
        with state_lock(record):
            kept = [r for r in _read(record) if r["row"].get("id") != item_id]
            _write(record, kept + [{"id": item_id, "index": at, "at": _iso_z(_now()), "row": row}])

    chief_plan.update(plan_path, mutate)
    row = removed[0]
    _log(plan_path, "dismissed", f"dismissed: {row['text']}", row)
    return row


def restore_question_file(plan_path: Path, item_id: str) -> Dict[str, Any]:
    """Undo: put the dismissed question back at its place; returns its row. Blocking.

    A question the chief asked again meanwhile is not doubled. An id taken by a
    newer question gets the next free one. No record raises
    `chief_plan.NothingWaiting`.
    """
    record = dismissed_file(plan_path)
    restored: List[Dict[str, Any]] = []

    def mutate(doc: Dict[str, Any]) -> None:
        with state_lock(record):
            rows = _read(record)
            entry = next((r for r in reversed(rows) if r["row"].get("id") == item_id), None)
            if entry is None:
                raise chief_plan.NothingWaiting(f"no dismissed question has the id {item_id!r}")
            row = dict(entry["row"])
            waiting = doc["waiting_on_owner"]
            question = _same_question(row.get("question") or row.get("text"))
            if not any(_same_question(w.get("question") or w.get("text")) == question for w in waiting):
                if any(w.get("id") == row["id"] for w in waiting):
                    row["id"] = chief_plan._next_id(doc)
                index = entry.get("index")
                waiting.insert(min(index, len(waiting)) if isinstance(index, int) and index >= 0
                               else len(waiting), row)
            restored.append(row)
            _write(record, [r for r in rows if r is not entry])

    chief_plan.update(plan_path, mutate)
    row = restored[0]
    _log(plan_path, "asked", f"restored: {row['text']}", row)
    return row


def asked_again(plan_path: Path, question: str, item_id: Optional[str] = None) -> Optional[str]:
    """The id of the dismissed question that `question` (or an explicit `item_id`) repeats, else None.

    `plan ask` and `plan wait` write nothing for it. An automatic `q<N>` id is
    reissued, so only an id the chief chose matches by id; the text always does.
    The idle-slots question matches only while `idle_covered` holds it.
    """
    text = _same_question(question)
    explicit = item_id if item_id and not chief_plan._AUTO_ID.fullmatch(item_id) else None
    for entry in reversed(_read(dismissed_file(plan_path))):
        row = entry["row"]
        if (explicit and row.get("id") == explicit) or \
                (text and _same_question(row.get("question") or row.get("text")) == text):
            return str(row.get("id") or "")
    return None


def idle_covered(plan_path: Path, idle_id: str, value: str) -> bool:
    """Whether a dismissed idle-slots question covers `value` idle slots now.

    The first read after the dismissal records the count it covers; a later read
    with another count drops the record, so the chief can ask about the new count.
    """
    record = dismissed_file(plan_path)
    with state_lock(record):
        rows = _read(record)
        entry = next((r for r in rows if r["row"].get("id") == idle_id), None)
        if entry is None:
            return False
        if "idle" not in entry:
            entry["idle"] = value
            _write(record, rows)
            return True
        if entry["idle"] == value:
            return True
        _write(record, [r for r in rows if r is not entry])
        return False
