"""The privacy scan over a snapshot, with the personal-data ratchet's own rules.

The rules and the machine-local term list are the vendored
``scripts/personal_data_ratchet.py``: user paths, personal email addresses,
the owner's handle as a value, and every term in the list (the webapp config's
``mirror_term_list_path``, else ``PERSONAL_DATA_TERMS``, else
``~/.config/personal-data/terms.toml``). The webapp config's
``mirror_scan_terms`` adds words on top. A rule with nothing to read makes the
result ``unknown``, which blocks a publish exactly like a match: an unread
list is never a pass. A list that is absent or unusable is one ``unknown``
entry that says where it was looked for and what to do. Findings carry file,
line and rule, never the matched text.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_RATCHET = Path(__file__).resolve().parents[2] / "scripts" / "personal_data_ratchet.py"
_MODULE_NAME = "personal_data_ratchet"
EXTRA_RULE = "term-mirror"
# The ``unknown`` key for a term list that is absent or unusable; the page shows its sentence on its own.
TERM_LIST = "term-list"
# The vendored ratchet takes its list's path from one module function, swapped
# for the length of a load, so two loads must not overlap.
_TERMS_LOCK = threading.Lock()
# A shorter word matches ordinary text everywhere; the ratchet's own minimum.
MIN_TERM = 3

CLEAR, BLOCKED, UNKNOWN = "clear", "blocked", "unknown"


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str


@dataclass
class ScanResult:
    state: str = CLEAR
    findings: List[Finding] = field(default_factory=list)
    unknown: Dict[str, str] = field(default_factory=dict)  # rule -> why it could not run
    scanned: int = 0
    seconds: float = 0.0  # reading and scanning the files; for the log, not the page

    def as_dict(self) -> Dict[str, object]:
        return {
            "state": self.state,
            "findings": [{"path": f.path, "line": f.line, "rule": f.rule} for f in self.findings],
            "unknown": dict(self.unknown),
            "scanned": self.scanned,
        }


def _ratchet() -> ModuleType:
    """The vendored ratchet, loaded by path once (``scripts/`` is not a package)."""
    loaded = sys.modules.get(_MODULE_NAME)
    if loaded is not None:
        return loaded
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _RATCHET)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {_RATCHET.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def clean_terms(raw: object) -> Tuple[str, ...]:
    """The config's extra scan words: strings of at least :data:`MIN_TERM` characters, deduplicated."""
    words: List[str] = []
    for item in raw if isinstance(raw, list) else []:
        word = str(item or "").strip()
        if len(word) >= MIN_TERM and word.lower() not in (w.lower() for w in words):
            words.append(word)
    return tuple(words)


def _term_list_name(ratchet: ModuleType, term_list: str) -> str:
    """Where the list is looked for, as the block line names it."""
    if term_list:
        return term_list
    if os.environ.get(ratchet.TERMS_ENV, "").strip():
        return f"the file {ratchet.TERMS_ENV} names"
    return "~/" + "/".join(ratchet.DEFAULT_TERMS)


def _missing_list(ratchet: ModuleType, term_list: str) -> str:
    if term_list:
        return (f"There is no privacy term list at {term_list}, the path set in Settings, so nothing is "
                "published. Create it there or change the path in Settings > Folders.")
    return ("This computer has no privacy term list, so nothing is published. "
            f"Create it at {_term_list_name(ratchet, '')}.")


def load_terms(personal_dir: Path, extra: Sequence[str],
               term_list: str = "") -> Tuple[Optional[object], Dict[str, str]]:
    """The ratchet's terms for ``personal_dir`` (its GitHub owner is the handle) plus ``extra``.

    ``term_list`` is the path saved in Settings; empty leaves the ratchet's own
    lookup. Returns ``(terms, unknown)``; ``terms`` is None when the list is
    there but could not be read, and ``unknown`` names every rule left with
    nothing to match, or the list alone when there is none.
    """
    try:
        ratchet = _ratchet()
    except (ImportError, OSError, SyntaxError) as exc:
        logger.warning("⚠️ team mirror: the personal-data scanner could not load (%s)", type(exc).__name__)
        return None, {"scanner": "the personal-data scanner could not be loaded"}
    try:
        with _TERMS_LOCK:
            lookup = ratchet.terms_path
            path = Path(term_list).expanduser() if term_list else lookup()
            ratchet.terms_path = lambda: path
            try:
                terms = ratchet.load_terms(personal_dir)
                missing = ratchet.read_term_list(path) is None
            finally:
                ratchet.terms_path = lookup
    except (ratchet.ConfigError, ratchet.NotConfirmed, RuntimeError, ValueError) as exc:
        logger.warning("⚠️ team mirror: the term list is unusable (%s)", type(exc).__name__)
        return None, {TERM_LIST: f"The privacy term list at {_term_list_name(ratchet, term_list)} could not be "
                                 f"used ({exc}), so nothing is published. Fix that file."}
    if extra:
        patterns = {**terms.patterns, EXTRA_RULE: ratchet._term_pattern(tuple(extra))}
        terms = ratchet.Terms(patterns, terms.handle, dict(terms.unknown))
    if missing:
        logger.warning("⚠️ team mirror: no term list where it is looked for; publishing stays blocked")
        return terms, {TERM_LIST: _missing_list(ratchet, term_list)}
    return terms, dict(terms.unknown)


def _decoded(data: bytes) -> Optional[str]:
    """Text of a file the scan reads; None for binary content (a NUL byte), as the ratchet skips it."""
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def scan(
    files: Iterable[Tuple[str, Optional[bytes]]],
    personal_dir: Path,
    extra_terms: Sequence[str],
    texts: Optional[Callable[[], Sequence[Tuple[str, str]]]] = None,
    term_list: str = "",
) -> ScanResult:
    """Scan each ``(path, bytes)`` of ``files``, then each ``(label, text)`` of ``texts()``.

    ``texts`` is called after the files, so the PR text can still be being
    drafted while they are scanned.
    """
    terms, unknown = load_terms(personal_dir, extra_terms, term_list)
    result = ScanResult(unknown=unknown)
    if terms is None:
        result.state = UNKNOWN
        return result
    ratchet = _ratchet()

    def scan_text(text: str, path: str) -> None:
        try:
            found = ratchet.scan_source(text, path, terms)
        except ratchet.NotConfirmed as exc:  # a Python file that does not parse
            result.unknown[path] = f"could not be read through ({type(exc).__name__})"
            return
        result.findings.extend(Finding(path, line, rule) for line, rule in found.findings)
        result.scanned += 1

    started = time.monotonic()
    for path, data in files:
        if data is None:
            result.unknown[path] = "could not be read (no file content in the snapshot, such as a submodule)"
            continue
        text = _decoded(data)
        if text is not None:
            scan_text(text, path)
    result.seconds = time.monotonic() - started
    for label, text in texts() if texts else ():
        scan_text(text, label)
    result.findings.sort(key=lambda f: (f.path, f.line, f.rule))
    if result.findings:
        result.state = BLOCKED
    elif result.unknown:
        result.state = UNKNOWN
    return result
