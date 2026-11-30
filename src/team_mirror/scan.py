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
line, rule and the matched line cut to :data:`EXCERPT_CHARS`. That text is for
the owner's sheet alone: it is never logged, saved, committed or sent on.
"""

from __future__ import annotations

import hashlib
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
_LOAD_LOCK = threading.Lock()
# A shorter word matches ordinary text everywhere; the ratchet's own minimum.
MIN_TERM = 3
# How much of a matched line the sheet shows: about three lines on a phone.
EXCERPT_CHARS = 120

CLEAR, BLOCKED, UNKNOWN = "clear", "blocked", "unknown"


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    in_file: bool = True  # False for the PR title or text, which no override publishes
    # The matched line and its hash, out of ``repr`` so no log line can carry them.
    before: str = field(default="", repr=False)
    match: str = field(default="", repr=False)
    after: str = field(default="", repr=False)
    digest: str = field(default="", repr=False)

    def as_dict(self) -> Dict[str, object]:
        return {"path": self.path, "line": self.line, "rule": self.rule, "in_file": self.in_file,
                "before": self.before, "match": self.match, "after": self.after}


@dataclass
class ScanResult:
    state: str = CLEAR
    findings: List[Finding] = field(default_factory=list)
    unknown: Dict[str, str] = field(default_factory=dict)  # rule -> why it could not run
    scanned: int = 0
    seconds: float = 0.0  # reading and scanning the files; for the log, not the page
    # Names the file findings an override accepts; empty when nothing may be overridden.
    review: str = ""

    def allows(self, review: str) -> bool:
        """True when the owner's override of ``review`` covers everything this scan found.

        An ``unknown`` rule, a match in the PR title or text, or findings other
        than the ones reviewed are never covered.
        """
        return bool(review) and review == self.review and all(f.in_file for f in self.findings)

    def as_dict(self) -> Dict[str, object]:
        return {
            "state": self.state,
            "findings": [f.as_dict() for f in self.findings],
            "review": self.review,
            "unknown": dict(self.unknown),
            "scanned": self.scanned,
        }


def _ratchet() -> ModuleType:
    """The vendored ratchet, loaded by path once (``scripts/`` is not a package)."""
    # The entry must be in ``sys.modules`` while the module runs (its dataclasses
    # look themselves up there), so the lock covers the lookup too: it is what
    # keeps another thread from taking the half-run module.
    with _LOAD_LOCK:
        loaded = sys.modules.get(_MODULE_NAME)
        if loaded is not None:
            return loaded
        spec = importlib.util.spec_from_file_location(_MODULE_NAME, _RATCHET)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {_RATCHET.name}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[_MODULE_NAME] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(_MODULE_NAME, None)
            raise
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
    except (Exception, SystemExit) as exc:  # any failed load blocks; the ratchet exits on a missing sibling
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


def _span(ratchet: ModuleType, terms: object, rule: str, line: str) -> Tuple[int, int]:
    """Where ``rule`` matched in ``line``; ``(0, 0)`` when the line does not show it.

    The ratchet reports line and rule only, so its own matchers are run again.
    """
    if rule in terms.patterns:
        found = terms.patterns[rule].search(line)
    elif rule == "handle-default" and terms.handle is not None:
        found = next((m for m in terms.handle.finditer(line)
                      if not ratchet._URL_BEFORE.search(line[:m.start()])
                      and not ratchet._ISSUE_AFTER.match(line[m.end():])), None)
    elif rule == "user-path":
        patterns = (ratchet._DRIVE_PATH, ratchet._MOUNT_PATH, ratchet._HOME_PATH)
        found = next((m for p in patterns for m in p.finditer(line) if ratchet._has_user_path(m.group(0))), None)
    elif rule == "personal-email":
        # One character before and two after: the ratchet reads them to tell a clone target from an address.
        found = next((m for m in ratchet._EMAIL.finditer(line)
                      if ratchet._has_personal_email(line[max(0, m.start() - 1):m.end() + 2])), None)
    else:  # bare-exempt: the marker itself
        found = ratchet._EXEMPT.search(line)
    return found.span() if found else (0, 0)


def _excerpt(line: str, span: Tuple[int, int]) -> Tuple[str, str, str]:
    """``line`` as (before, match, after), at most :data:`EXCERPT_CHARS` around the match."""
    start, end = span
    first, last = len(line) - len(line.lstrip()), len(line.rstrip())
    low, high = first, last
    if high - low > EXCERPT_CHARS:
        # Centre the match; one longer than the excerpt is cut at its end.
        lead = max(0, EXCERPT_CHARS - (end - start)) // 2
        low = max(first, min(start - lead, last - EXCERPT_CHARS))
        high = low + EXCERPT_CHARS
    start, end = min(max(start, low), high), min(max(end, low), high)
    return (("…" if low > first else "") + line[low:start], line[start:end],
            line[end:high] + ("…" if high < last else ""))


def _review_id(findings: Sequence[Finding]) -> str:
    seen = "\n".join(f"{f.path}\0{f.line}\0{f.rule}\0{f.digest}" for f in findings)
    return hashlib.sha256(seen.encode("utf-8", errors="replace")).hexdigest()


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

    def scan_text(text: str, path: str, in_file: bool = True) -> None:
        try:
            found = ratchet.scan_source(text, path, terms)
        except ratchet.NotConfirmed as exc:  # a Python file that does not parse
            result.unknown[path] = f"could not be read through ({type(exc).__name__})"
            return
        lines = text.splitlines()  # the ratchet's own line numbering
        for number, rule in found.findings:
            line = lines[number - 1]
            result.findings.append(Finding(
                path, number, rule, in_file, *_excerpt(line, _span(ratchet, terms, rule, line)),
                digest=hashlib.sha256(line.encode("utf-8", errors="replace")).hexdigest()))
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
        scan_text(text, label, in_file=False)
    result.findings.sort(key=lambda f: (f.path, f.line, f.rule))
    if result.findings:
        result.state = BLOCKED
    elif result.unknown:
        result.state = UNKNOWN
    in_files = [f for f in result.findings if f.in_file]
    if in_files and not result.unknown:
        result.review = _review_id(in_files)
    return result
