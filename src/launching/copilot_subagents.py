"""One model for every Copilot CLI sub-agent, written into Copilot's settings.

Copilot CLI picks a sub-agent's model from ``subagents.agents.<name>.model`` in
its settings file (``copilot help config``, CLI 1.0.129). It has no switch for
"every sub-agent", and ``copilot config`` refuses that key ("Edit settings.json
directly"), so Lite edits the file: it sets the chosen model on every sub-agent
it can list, keeping every other key, with a ``.bak`` of the previous file.
The model may be Copilot's own ``"inherit"`` keyword, which runs each
sub-agent on its parent session's model; Copilot resolves it per session, so
a Coding agent model change needs no rewrite.

The sub-agents it lists:

- the built-ins Copilot ships, one ``definitions/<name>.agent.yaml`` in the
  newest CLI package under ``%LOCALAPPDATA%/copilot/pkg``;
- personal agents in ``<COPILOT_HOME>/agents/``;
- each fleet repo's ``.github/agents/`` and ``.claude/agents/``;
- any name the settings file already configures.

Plugin agents (``<plugin>:<file>``) are not listed: their folder layout is not
proven on this machine; one already configured in the file is still covered.

A ledger in Lite's state folder records what each write replaced, so turning
the setting off restores only the keys Lite wrote and leaves a model the owner
set by hand since then alone. A repo-scoped ``.github/copilot/settings.json``
(or ``settings.local.json``) that already exists gets the same write; Lite
creates none. The CLI holds its own lock on the user file while it writes it;
Lite cannot take that lock, so the write is a whole-file atomic replace.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.chief import copilot_state
from src.webapp_settings.values import COPILOT_SUBAGENT_INHERIT

logger = logging.getLogger(__name__)

LEDGER_NAME = "subagent-model.json"
_AGENT_DIRS = (".github/agents", ".claude/agents")
_REPO_SETTINGS = (".github/copilot/settings.json", ".github/copilot/settings.local.json")
_VERSION_RE = re.compile(r"^\d+(\.\d+)*$")


@dataclass
class FileResult:
    """One settings file: ``applied`` | ``unchanged`` | ``error``, and why it failed."""

    path: str
    state: str
    agents: int = 0
    error: str = ""


@dataclass
class SyncResult:
    """The whole sync: ``applied`` | ``unchanged`` | ``partial`` | ``error``.

    ``builtins`` is ``found`` or ``unknown``: with the CLI package not found
    the built-in sub-agents could not be listed, so the set may be incomplete.
    """

    state: str
    model: str
    agents: int
    builtins: str
    files: List[FileResult] = field(default_factory=list)

    def to_payload(self) -> Dict[str, Any]:
        return asdict(self)


# The last sync in this process, which Settings shows; empty until one has run.
_LAST: Dict[str, SyncResult] = {}


def last_payload() -> Dict[str, Any]:
    """The last sync's result, or ``unknown`` before this process ran one."""
    last = _LAST.get("result")
    return last.to_payload() if last is not None else {"state": "unknown"}


def repo_roots(projects_dir: str) -> List[Path]:
    """The fleet repos: each folder directly in the projects folder."""
    if not projects_dir:
        return []
    try:
        return sorted(p for p in Path(projects_dir).iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return []


def settings_path(home: Optional[Path] = None) -> Path:
    """The Copilot user settings file."""
    return (home or copilot_state.copilot_home()) / "settings.json"


def default_pkg_root() -> Path:
    """Where the Copilot CLI unpacks each downloaded version on Windows."""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Local"
    return root / "copilot" / "pkg"


def _version_key(name: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in name.split("."))


def builtin_definitions_dir(pkg_root: Optional[Path] = None) -> Optional[Path]:
    """The newest package's ``definitions`` folder, or None when none is found."""
    root = pkg_root or default_pkg_root()
    try:
        versions = [
            version
            for platform in root.iterdir() if platform.is_dir()
            for version in platform.iterdir()
            if version.is_dir() and _VERSION_RE.match(version.name) and (version / "definitions").is_dir()
        ]
    except OSError:
        return None
    if not versions:
        return None
    return max(versions, key=lambda p: _version_key(p.name)) / "definitions"


def _agent_name(path: Path) -> str:
    name = path.name
    for suffix in (".agent.yaml", ".agent.md", ".md"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return ""


def _names_in(folder: Path, pattern: str) -> Set[str]:
    try:
        return {n for n in (_agent_name(p) for p in folder.glob(pattern) if p.is_file()) if n}
    except OSError:
        return set()


def agent_names(
    repo_roots: Iterable[Path], *, home: Optional[Path] = None, pkg_root: Optional[Path] = None,
) -> Tuple[Set[str], bool]:
    """Every sub-agent name Lite can list, and whether the built-ins were found."""
    names: Set[str] = set()
    definitions = builtin_definitions_dir(pkg_root)
    if definitions is not None:
        names |= _names_in(definitions, "*.agent.yaml")
    names |= _names_in((home or copilot_state.copilot_home()) / "agents", "*.md")
    for repo in repo_roots:
        for sub in _AGENT_DIRS:
            names |= _names_in(repo / sub, "*.md")
    return names, definitions is not None


def repo_settings_files(repo_roots: Iterable[Path]) -> List[Path]:
    """The repo-scoped Copilot settings files that exist under the fleet repos."""
    return [repo / rel for repo in repo_roots for rel in _REPO_SETTINGS if (repo / rel).is_file()]


def _ledger_path() -> Path:
    return copilot_state.state_dir() / LEDGER_NAME


def _read_ledger() -> Dict[str, Dict[str, Dict[str, Any]]]:
    raw = read_json_or(_ledger_path(), {}, "copilot sub-agent ledger", expect=dict)
    files = raw.get("files")
    return files if isinstance(files, dict) else {}


def _write_ledger(files: Dict[str, Dict[str, Dict[str, Any]]]) -> None:
    path = _ledger_path()
    runtime_files.make_dirs(path.parent)
    atomic_write_json(path, {"version": 1, "files": files})


def _read_settings(path: Path, *, create: bool) -> Tuple[Optional[Dict[str, Any]], str]:
    """``(document, "")``, or ``(None, reason)`` when it must not be rewritten."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ({}, "") if create else (None, "file not found")
    except (OSError, ValueError) as exc:
        return None, f"cannot read: {exc.__class__.__name__}"
    if not isinstance(data, dict):
        return None, "not a JSON object"
    return data, ""


def _agents_of(data: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    group = data.get("subagents")
    if group is None:
        return {}, ""
    if not isinstance(group, dict):
        return None, "subagents is not an object"
    agents = group.get("agents")
    if agents is None:
        return {}, ""
    if not isinstance(agents, dict):
        return None, "subagents.agents is not an object"
    bad = sorted(name for name, entry in agents.items() if not isinstance(entry, dict))
    if bad:
        return None, f"sub-agent entry is not an object: {', '.join(bad)}"
    return agents, ""


def _store_agents(data: Dict[str, Any], agents: Dict[str, Any]) -> None:
    group = data.get("subagents") if isinstance(data.get("subagents"), dict) else {}
    if agents:
        group["agents"] = agents
    else:
        group.pop("agents", None)
    if group:
        data["subagents"] = group
    else:
        data.pop("subagents", None)


def _enforce(agents: Dict[str, Any], names: Set[str], model: str, record: Dict[str, Dict[str, Any]]) -> int:
    """Set ``model`` on every name; ``record`` keeps what each first write replaced."""
    changed = 0
    for name in sorted(names | set(agents)):
        entry = agents.setdefault(name, {})
        if entry.get("model") == model:
            continue
        if name not in record:
            record[name] = {"had": entry.get("model")}
        record[name]["wrote"] = model
        entry["model"] = model
        changed += 1
    return changed


def _restore(agents: Dict[str, Any], record: Dict[str, Dict[str, Any]]) -> int:
    """Put back what Lite replaced, only where its own write still stands."""
    changed = 0
    for name, item in record.items():
        entry = agents.get(name)
        if entry is None or entry.get("model") != item.get("wrote"):
            continue
        if item.get("had") is None:
            entry.pop("model", None)
            if not entry:
                agents.pop(name)
        else:
            entry["model"] = item["had"]
        changed += 1
    return changed


def _write_settings(path: Path, data: Dict[str, Any]) -> None:
    if path.is_file():
        runtime_files.save_bytes(path.with_name(path.name + ".bak"), path.read_bytes())
    else:
        runtime_files.make_dirs(path.parent)
    atomic_write_json(path, data)


def _sync_file(
    path: Path, model: str, names: Set[str], record: Dict[str, Dict[str, Any]], *, create: bool,
) -> FileResult:
    data, reason = _read_settings(path, create=create and bool(model))
    if data is None:
        if not model and reason == "file not found":
            return FileResult(str(path), "unchanged")
        return FileResult(str(path), "error", error=reason)
    agents, reason = _agents_of(data)
    if agents is None:
        return FileResult(str(path), "error", error=reason)
    changed = _enforce(agents, names, model, record) if model else _restore(agents, record)
    if not changed:
        return FileResult(str(path), "unchanged", agents=len(agents) if model else 0)
    _store_agents(data, agents)
    try:
        _write_settings(path, data)
    except (OSError, ValueError) as exc:
        return FileResult(str(path), "error", error=f"cannot write: {exc.__class__.__name__}")
    return FileResult(str(path), "applied", agents=changed)


def _overall(files: List[FileResult]) -> str:
    states = {f.state for f in files}
    if "error" in states:
        return "error" if states == {"error"} else "partial"
    return "applied" if "applied" in states else "unchanged"


def sync(
    model: str, repo_roots: Iterable[Path], *, home: Optional[Path] = None, pkg_root: Optional[Path] = None,
) -> SyncResult:
    """Make every listed sub-agent run on ``model``; ``""`` restores what Lite replaced.

    Never raises: a file that cannot be read or written is its own ``error``
    entry, and a settings file that does not parse is never overwritten.
    """
    roots = [Path(r) for r in repo_roots]
    names, builtins = agent_names(roots, home=home, pkg_root=pkg_root) if model else (set(), True)
    ledger = _read_ledger()
    before = json.dumps(ledger, sort_keys=True)
    targets = [(settings_path(home), True)] + [(p, False) for p in repo_settings_files(roots)]
    if not model:
        known = {str(p) for p, _ in targets}
        targets += [(Path(p), False) for p in ledger if p not in known]
    files: List[FileResult] = []
    for path, create in targets:
        record = ledger.setdefault(str(path), {})
        result = _sync_file(path, model, names, record, create=create)
        files.append(result)
        if not model and result.state != "error":
            ledger.pop(str(path), None)
        elif not record:
            ledger.pop(str(path), None)
    if json.dumps(ledger, sort_keys=True) != before:
        try:
            _write_ledger(ledger)
        except (OSError, ValueError) as exc:
            files.append(FileResult(str(_ledger_path()), "error", error=f"cannot write: {exc.__class__.__name__}"))
    result = SyncResult(
        state=_overall(files), model=model, builtins="found" if builtins else "unknown",
        agents=len(names) if model else sum(f.agents for f in files), files=files,
    )
    _log(result)
    _LAST["result"] = result
    return result


def _log(result: SyncResult) -> None:
    failed = [f for f in result.files if f.state == "error"]
    for item in failed:
        logger.warning("⚠️ copilot sub-agents: %s not updated: %s", Path(item.path).name, item.error)
    if result.builtins == "unknown":
        logger.warning("⚠️ copilot sub-agents: Copilot's built-in sub-agents not found; only listed names covered")
    if result.model == COPILOT_SUBAGENT_INHERIT:
        logger.info("ℹ️ copilot sub-agents: parent's model inherited on %d sub-agent(s), %s", result.agents, result.state)
    elif result.model:
        logger.info("ℹ️ copilot sub-agents: %s on %d sub-agent(s), %s", result.model, result.agents, result.state)
    else:
        logger.info("ℹ️ copilot sub-agents: Lite's model keys restored on %d sub-agent(s), %s", result.agents, result.state)
