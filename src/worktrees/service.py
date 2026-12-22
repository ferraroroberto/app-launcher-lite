"""The worktree sweep's passes and the owner's decisions on what is left.

A pass runs the Copilot folder's sweep, which removes the ``finished``
worktrees when asked to apply. The ``has-work`` and ``unknown`` ones become the Board's
"Leftover worktrees" list, held in memory so the 5 s Board poll only copies it.
Passes and removals hold one lock, so two never work on one tree at once. Keep
has its own, so a tap never waits out a running pass.

The list's ``state`` keeps four answers apart: ``unread`` (no pass yet), ``ok``,
``unavailable`` (that folder cannot serve it) and ``unknown`` (the pass failed).
Only ``ok`` makes the count mean anything.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src import runtime_files
from src._json_io import read_json_or
from src.git_utils import run_git
from src.progress.run_tracker import RUNNING, RunProgress, idle_run
from src.worktrees.contract import (
    CLASS_UNKNOWN,
    FINISHED,
    HAS_WORK,
    Cards,
    SweepContract,
    SweepFailed,
    SweepUnavailable,
)
from src.worktrees.facts import Facts, read_facts

logger = logging.getLogger(__name__)

KEEPS_FILE = Path(__file__).resolve().parents[2] / "webapp" / "worktree-keeps.json"

UNREAD = "unread"
OK = "ok"
UNAVAILABLE = "unavailable"
UNKNOWN = "unknown"


class NotListed(Exception):
    """No leftover has that id; the list has moved on."""


class Refused(Exception):
    """Nothing was done; the message says why."""

    outcome = "kept"


class Failed(Refused):
    """The teardown ran and the tree is still there."""

    outcome = "failed"


@dataclass(frozen=True)
class Settings:
    fleet_config_dir: str
    projects_dir: str


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


class WorktreeSweep:
    def __init__(
        self,
        *,
        load: Callable[[str], Any] = SweepContract.load,
        facts: Callable[[Path], Facts] = read_facts,
        keeps_file: Path = KEEPS_FILE,
    ) -> None:
        self._load = load
        self._facts = facts
        self._keeps_file = keeps_file
        self._work = threading.Lock()
        self._keeps_lock = threading.Lock()
        # The one removal job has its own lock, so a tap never waits out a pass.
        self._removal = RunProgress()
        self._removal_lock = threading.Lock()
        self._removal_dismissed = 0
        self._state = UNREAD
        self._reason = ""
        self._scanned_at: Optional[str] = None
        self._scanned_tick: Optional[float] = None
        # id -> (the row the Board shows, its folder). Replaced whole, never
        # edited in place, so a poll reads it without the lock.
        self._items: Dict[str, Tuple[Dict[str, Any], Path]] = {}

    # ------------------------------------------------------------ reading

    def age_seconds(self) -> Optional[float]:
        """Since the last pass ended; ``None`` before the first."""
        return None if self._scanned_tick is None else time.monotonic() - self._scanned_tick

    def section(self) -> Dict[str, Any]:
        keeps = self._read_keeps()
        rows = [row for row, _ in self._items.values()]
        kept = [r for r in rows if r["mark"] and keeps.get(r["key"]) == r["mark"]]
        return {
            "state": self._state,
            "reason": self._reason,
            "scanned_at": self._scanned_at,
            "items": [{k: v for k, v in r.items() if k != "key"} for r in rows if r not in kept],
            "kept": len(kept),
            "removal": self.removal(),
        }

    def removal(self) -> Dict[str, Any]:
        """The running or last removal job, until a Refresh dismisses it."""
        run = self._removal.snapshot()
        return idle_run() if run is None or run["run"] <= self._removal_dismissed else run

    def dismiss_removal(self) -> None:
        run = self._removal.snapshot()
        if run is not None and run["state"] != RUNNING:
            self._removal_dismissed = run["run"]

    def _removing(self) -> Optional[str]:
        run = self._removal.snapshot()
        return run["current"] if run is not None and run["state"] == RUNNING else None

    def path_of(self, wid: str) -> Path:
        entry = self._items.get(wid)
        if entry is None:
            raise NotListed(wid)
        return entry[1]

    # ------------------------------------------------------------ passes

    def run_pass(self, settings: Settings, cards: Callable[[], Cards], *, apply: bool) -> None:
        """One read pass, then the ``finished`` removals when ``apply``."""
        with self._work:
            try:
                contract = self._load(settings.fleet_config_dir)
                keep = self._unchanged_keeps()
                findings = contract.scan(Path(settings.projects_dir), cards(), apply=apply, keep=keep)
                failed = self._note_removals([f for f in findings if _key(f.path) not in keep])
                # A kept tree judged finished stays listed (hidden), so it is still counted.
                leftovers = [
                    f for f in findings
                    if f.cls in (HAS_WORK, CLASS_UNKNOWN) or (f.cls == FINISHED and _key(f.path) in keep)
                ]
                items = {}
                for finding in leftovers + failed:
                    row = self._row(contract, finding)
                    items[row["id"]] = (row, Path(finding.path))
            except SweepUnavailable as exc:
                self._finish(UNAVAILABLE, str(exc), {})
            except SweepFailed as exc:
                logger.warning("⚠️ worktree sweep failed: %s", exc)
                self._finish(UNKNOWN, str(exc), {})
            except Exception as exc:  # noqa: BLE001 — a failed pass is unknown, never empty
                logger.exception("❌ worktree sweep failed")
                self._finish(UNKNOWN, f"The sweep failed: {type(exc).__name__}", {})
            else:
                self._finish(OK, "", items)
                self._prune_keeps()

    def _finish(self, state: str, reason: str, items: Dict[str, Tuple[Dict[str, Any], Path]]) -> None:
        self._items = items
        self._state, self._reason = state, reason
        self._scanned_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._scanned_tick = time.monotonic()

    def _note_removals(self, findings: List[Any]) -> List[Any]:
        """Log each removal; return the finished trees that did not go."""
        failed = []
        for finding in (f for f in findings if f.cls == FINISHED):
            if finding.outcome == "REMOVED":
                logger.info("✅ worktree sweep: removed %s (finished)", finding.name)
            elif finding.outcome.startswith("STAYS"):
                logger.warning("⚠️ worktree sweep: %s not removed: %s", finding.name, finding.outcome)
                finding.evidence = f"Finished, but it could not be removed: {finding.outcome}"
                failed.append(finding)
        return failed

    def _row(self, contract: Any, finding: Any) -> Dict[str, Any]:
        path = Path(finding.path)
        # A linked worktree's .git is a file; a primary checkout is listed only
        # as unreadable and takes no action.
        linked = (path / ".git").is_file()
        facts = self._facts(path) if linked else Facts()
        repo, number = contract.parse_name(path.name)
        removable = linked and contract.removable(path.name)
        if repo is None:
            common = run_git(path, ["rev-parse", "--path-format=absolute", "--git-common-dir"]) if linked else None
            repo = Path(common).parent.name if common else path.name
        has_work = finding.cls == HAS_WORK
        return {
            "key": _key(path),
            "id": hashlib.sha256(_key(path).encode("utf-8")).hexdigest()[:12],
            "name": path.name,
            "repo": repo,
            "number": number,
            "state": "has-work" if has_work else "unknown",
            # An unknown tree's own words say what could not be established.
            "why": "" if has_work else finding.evidence,
            "branch": facts.branch,
            "files": facts.files,
            "unpushed": facts.unpushed,
            "ahead": facts.ahead,
            "last_touched": facts.last_touched,
            "mark": facts.mark,
            "issue": finding.issue,
            "closed_at": finding.closed_at,
            "can_view": linked,
            "can_remove": removable,
        }

    # ------------------------------------------------------------ keep

    def _read_keeps(self) -> Dict[str, str]:
        return read_json_or(self._keeps_file, {}, "worktree keeps", expect=dict)

    def _write_keeps(self, keeps: Dict[str, str]) -> None:
        runtime_files.make_dirs(self._keeps_file.parent)
        runtime_files.save_text(self._keeps_file, json.dumps(keeps, indent=2))

    def _unchanged_keeps(self) -> List[str]:
        """The kept folders that still hold what they held when kept."""
        return [
            key for key, mark in self._read_keeps().items()
            if os.path.isdir(key) and self._facts(Path(key)).mark == mark
        ]

    def _prune_keeps(self) -> None:
        """Forget the keeps of folders that are gone."""
        with self._keeps_lock:
            keeps = self._read_keeps()
            live = {k: v for k, v in keeps.items() if os.path.isdir(k)}
            if live != keeps:
                try:
                    self._write_keeps(live)
                except OSError as exc:
                    logger.warning("⚠️ worktree keeps not pruned: %s", exc)

    def keep(self, wid: str, mark: Optional[str]) -> None:
        """Hide the row until the tree changes."""
        with self._keeps_lock:
            entry = self._items.get(wid)
            if entry is None:
                raise NotListed(wid)
            row = entry[0]
            if self._removing() == wid:
                raise Refused("It is being removed.")
            if not row["mark"]:
                raise Refused("This worktree can't be read, so a change in it could not be noticed.")
            if mark != row["mark"]:
                raise Refused("It changed since you looked. Read the row again.")
            self._write_keeps({**self._read_keeps(), row["key"]: row["mark"]})
            logger.info("ℹ️ worktree sweep: keeping %s", row["name"])

    # ------------------------------------------------------------ remove

    def begin_removal(self, wid: str) -> None:
        """Claim the one removal job for ``wid``; :meth:`run_removal` does the work."""
        with self._removal_lock:
            entry = self._items.get(wid)
            if entry is None:
                raise NotListed(wid)
            if self._removing() is not None:
                raise Refused("A removal is already running.")
            if not entry[0]["can_remove"]:
                raise Refused("Not a <repo>-wt-<N> worktree; remove it by hand.")
            self._removal.begin(1)
            self._removal.started(wid)

    def run_removal(
        self, wid: str, mark: Optional[str], settings: Settings, cards: Callable[[], Cards],
    ) -> None:
        """The job: remove, then record the outcome and its plain reason."""
        items = self._items
        row = items[wid][0] if wid in items else {}
        index = list(items).index(wid) if wid in items else 0
        outcome, reason = "removed", ""
        try:
            self.remove(wid, mark, settings, cards)
        except Refused as exc:
            outcome, reason = exc.outcome, str(exc)
        except NotListed:
            outcome, reason = "kept", "It is no longer on the list."
        except Exception as exc:  # noqa: BLE001 — the job always ends with an outcome
            logger.exception("❌ worktree sweep: removal failed")
            outcome, reason = "failed", f"The removal stopped: {type(exc).__name__}"
        self._removal.record({
            "id": wid, "name": row.get("name", ""), "repo": row.get("repo"),
            "number": row.get("number"), "index": index, "outcome": outcome, "reason": reason,
        })
        self._removal.finish()

    def remove(
        self, wid: str, mark: Optional[str], settings: Settings, cards: Callable[[], Cards],
    ) -> None:
        """The owner's confirmed Remove, through the safe teardown."""
        with self._work:
            entry = self._items.get(wid)
            if entry is None:
                raise NotListed(wid)
            row, path = entry
            if not row["can_remove"]:
                raise Refused("Not a <repo>-wt-<N> worktree; remove it by hand.")
            try:
                contract = self._load(settings.fleet_config_dir)
            except SweepUnavailable as exc:
                raise Refused(str(exc)) from exc
            now = self._facts(path)
            if now.mark != mark:
                self._items = {**self._items, wid: ({**row, **vars(now)}, path)}
                raise Refused("It changed since you looked. Read the row again.")
            held = contract.holder(path, cards())
            if held:
                raise Refused(held)
            code, reason = contract.remove(path)
            if code != 0 or path.exists():
                logger.warning(
                    "⚠️ worktree sweep: %s not removed (exit %s): %s", row["name"], code, reason)
                # Exit 2 is the helper refusing before it touches anything.
                if code == 2:
                    raise Refused(reason)
                self._items = {**self._items, wid: ({**row, **vars(self._facts(path))}, path)}
                raise Failed(reason or "The folder is still there.")
            self._items = {k: v for k, v in self._items.items() if k != wid}
            logger.info(
                "✅ worktree sweep: removed %s on the owner's tap (changed files: %s)",
                row["name"], now.files,
            )
