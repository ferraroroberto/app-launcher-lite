"""The Copilot folder's worktree sweep and safe remover, run as commands.

The read pass is ``chief_ops.py leftovers`` and every removal is
``worktree_claim.py remove-worktree`` (the junction-safe teardown). The launcher
reimplements neither and never deletes a worktree itself, so a missing or older
folder is its own outcome, :class:`SweepUnavailable`, never an empty list.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src._fleet_contract import fleet_python
from src.board.owner import owner_checks
from src.clients import gitlab as forge
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

#: A live session as the sweep reads it: ``session_id``, ``project_dir``, ``alive``.
Cards = Optional[Sequence[Dict[str, Any]]]

FINISHED = "finished"
HAS_WORK = "has-work"
CLASS_UNKNOWN = "unknown"

# A pass asks git, and for some trees the forge, once per worktree; a cut-off one
# is safe, since the teardown drops a tree's junctions before it deletes anything.
_PASS_TIMEOUT_SECONDS = 600.0
_CHECK_TIMEOUT_SECONDS = 120.0
_REMOVE_TIMEOUT_SECONDS = 300.0

_WORKTREE_NAME = re.compile(r"^(?P<repo>.+)-wt-(?P<number>\d+)$")
_REFUSING = "REFUSING: "
_NOT_REMOVED = re.compile(r"^Worktree NOT removed \((?P<why>.+)\):")
# Where the helper turns from the reason to what a terminal user should do next.
_ADVICE = re.compile(
    r" Save them, then | Nothing was touched| -- refusing to | -- deleting it | Pass --| Unlink it ")
_ISSUE_REF = re.compile(r"\s*\([\w-]+#\d+\)")
_NEEDED = ("chief_ops.py", "chief/lite_leftovers.py", "worktree_claim.py")


class SweepUnavailable(Exception):
    """The Copilot folder cannot serve the sweep; its message is what the card says."""


class SweepFailed(Exception):
    """The sweep ran and could not answer; its message says why."""


@dataclass
class Finding:
    """One worktree as the sweep judged it."""

    name: str
    path: Path
    cls: str
    evidence: str = ""
    outcome: str = ""
    repo: Optional[str] = None
    number: Optional[int] = None
    issue: str = "none"
    closed_at: Optional[str] = None


def refusal_reason(stderr: str, path: Path) -> str:
    """The removal helper's own words for why the tree stayed, without its operator advice."""
    lines = [s for s in (line.strip() for line in stderr.splitlines()) if s and not s.startswith("#")]
    refusing = next((s for s in lines if s.startswith(_REFUSING)), None)
    if refusing:
        text = refusing[len(_REFUSING):]
    else:
        text = lines[-1] if lines else ""
        held = _NOT_REMOVED.match(text)
        if held:
            text = held.group("why")
    for spelling in (str(path), os.path.realpath(path)):
        text = text.replace(spelling, "this folder")
    text = _ADVICE.split(text, maxsplit=1)[0]
    text = _ISSUE_REF.sub("", text).strip().removeprefix("this folder -- ")
    text = text.replace(" -- ", ": ").rstrip(". ")
    return f"{text[0].upper()}{text[1:]}." if text else ""


class SweepContract:
    """The commands one pass or one removal runs."""

    def __init__(
        self,
        lib_dir: Path,
        python: Path,
        env: Callable[[], Dict[str, str]] = owner_checks.cli_env,
    ) -> None:
        self._lib = lib_dir
        self._python = python
        self._env = env

    @classmethod
    def load(cls, fleet_config_dir: str) -> "SweepContract":
        if not str(fleet_config_dir or "").strip():
            raise SweepUnavailable("The Copilot folder is not set in Settings.")
        root = Path(fleet_config_dir)
        lib = root / "skills" / "_lib"
        if not all((lib / name).is_file() for name in _NEEDED):
            raise SweepUnavailable("The Copilot folder in Settings has no worktree sweep; update it.")
        return cls(lib, fleet_python(root))

    def _spawn(
        self, script: str, args: Sequence[str], stdin: str, timeout: float,
    ) -> "subprocess.CompletedProcess[str]":
        try:
            env = self._env()
        except forge.GlabError as exc:
            raise SweepFailed(f"The GitLab sign-in could not be read: {exc}") from exc
        try:
            return subprocess.run(
                [str(self._python), str(self._lib / script), *args],
                input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, creationflags=NO_WINDOW, env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise SweepFailed(f"The sweep did not run: {type(exc).__name__}") from exc

    def _leftovers(
        self, args: Sequence[str], cards: Cards, timeout: float, keep: Sequence[str] = (),
    ) -> Dict[str, Any]:
        stdin = json.dumps({"sessions": None if cards is None else list(cards), "keep": list(keep)})
        proc = self._spawn("chief_ops.py", ["leftovers", *args], stdin, timeout)
        try:
            answer = json.loads((proc.stdout or "").strip().splitlines()[-1])
            if not answer.get("ok"):
                raise SweepFailed(str(answer.get("error") or "The sweep gave no reason."))
        except (ValueError, IndexError, AttributeError) as exc:
            logger.warning(
                "⚠️ worktree sweep exited %s with no answer: %s",
                proc.returncode, (proc.stderr or "").strip()[-2000:])
            raise SweepFailed(f"The sweep gave no answer (exit {proc.returncode}).") from exc
        return answer

    def scan(
        self, root: Path, cards: Cards, *, apply: bool, keep: Sequence[str] = (),
    ) -> List[Finding]:
        """One finding per worktree under ``root``; ``apply`` removes the ``finished`` ones.

        ``keep`` names the folders the owner marked Keep, which it leaves alone.
        """
        args = ["--root", str(root), *(["--apply"] if apply else [])]
        rows = self._leftovers(args, cards, _PASS_TIMEOUT_SECONDS, keep).get("findings")
        try:
            return [Finding(**{**row, "path": Path(row["path"])}) for row in rows]
        except (TypeError, KeyError) as exc:
            raise SweepFailed("The sweep answered in a shape this app does not read.") from exc

    def holder(self, path: Path, cards: Cards) -> Optional[str]:
        """Why ``path`` may not be removed now, or ``None`` when nothing holds it."""
        try:
            return self._leftovers(["--check", str(path)], cards, _CHECK_TIMEOUT_SECONDS)["held"]
        except (SweepFailed, KeyError) as exc:
            logger.warning("⚠️ worktree sweep: holder of %s unread: %s", path, exc)
            return "Can't tell whether it is in use right now."

    def remove(self, path: Path) -> Tuple[int, str]:
        """The safe teardown: ``(0, "")`` when the tree went, else its code and why."""
        try:
            proc = self._spawn(
                "worktree_claim.py", ["remove-worktree", str(path)], "", _REMOVE_TIMEOUT_SECONDS)
        except SweepFailed as exc:
            logger.warning("⚠️ worktree sweep: teardown of %s did not run: %s", path, exc)
            return 1, "The safe helper did not run to the end."
        if proc.returncode == 0:
            return 0, ""
        said = (proc.stderr or "").strip()
        logger.warning("⚠️ worktree sweep: teardown said: %s", said[-2000:])
        return proc.returncode, refusal_reason(said, path) or (
            f"The safe helper exited {proc.returncode} and gave no reason.")

    @staticmethod
    def removable(name: str) -> bool:
        """Only a ``<repo>-wt-<N>`` folder, the shape the sweep lists."""
        return bool(_WORKTREE_NAME.match(name))

    @staticmethod
    def parse_name(name: str) -> Tuple[Optional[str], Optional[int]]:
        """``(repo, issue)`` from a ``<repo>-wt-<N>`` folder name, else ``(None, None)``."""
        match = _WORKTREE_NAME.match(name)
        if not match:
            return None, None
        return match.group("repo"), int(match.group("number"))
