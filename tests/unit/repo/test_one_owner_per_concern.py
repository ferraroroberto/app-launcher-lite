"""Guard: the tolerant JSON reader, a watched run's progress and the page's polls each keep one owner."""

from __future__ import annotations

import re
from pathlib import Path

from src._json_io import read_json_or

_ROOT = Path(__file__).resolve().parents[3]
# The reader itself, plus readers whose "missing" and "unreadable" are different answers
# (installer_declaration.py is also vendored and stdlib-only, so it cannot import the reader).
_OK = {"src/_json_io.py", "src/chief_session_end.py", "src/desktop/lid_keep_awake.py", "src/launching/copilot_remote.py",
       "src/launching/copilot_subagents.py", "src/installer_declaration.py", "src/self_restart.py"}
_HAND_ROLLED = re.compile(r"json\.loads\([^\n]*\.read_text\([^\n]*\n(?:[^\n]*\n){0,1}\s*except FileNotFoundError")
_STATIC = _ROOT / "app" / "webapp" / "static"
_TIMER_POLL = re.compile(r"setTimeout\([^;]*POLL[A-Z_]*_MS")
# Loops that predate this gate. The set only shrinks.
_TIMER_POLL_OK: set[str] = set()
_RUN_TRACKER = "src/progress/run_tracker.py"


def _module(rel: str) -> str:
    return (_STATIC / rel).read_text(encoding="utf-8")


def test_tolerant_json_reads_go_through_read_json_or() -> None:
    offenders = [
        rel for base in ("src", "app") for path in sorted((_ROOT / base).rglob("*.py"))
        if (rel := path.relative_to(_ROOT).as_posix()) not in _OK and _HAND_ROLLED.search(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, "a hand-rolled 'read JSON, missing is the default' block; use read_json_or:\n  " + "\n  ".join(offenders)


def test_watched_run_progress_has_one_tracker() -> None:
    offenders = [
        rel for base in ("src", "app") for path in sorted((_ROOT / base).rglob("*.py"))
        if (rel := path.relative_to(_ROOT).as_posix()) != _RUN_TRACKER
        and '"current": None' in (code := path.read_text(encoding="utf-8")) and '"finished_at": None' in code
    ]
    assert not offenders, f"a second run tracker; drive {_RUN_TRACKER}: {offenders}"


def test_page_polls_are_not_hand_rolled_on_a_timer() -> None:
    offenders = [
        rel for path in sorted(_STATIC.rglob("*.js"))
        if (rel := path.relative_to(_STATIC).as_posix()) not in _TIMER_POLL_OK
        and not rel.startswith(("_vendored/", "vendor/")) and _TIMER_POLL.search(_module(rel))
    ]
    assert not offenders, f"a hand-rolled poll loop; use _vendored/data/poll startPoll: {offenders}"


def test_the_context_ring_runs_on_one_start_poll() -> None:
    code = _module("sessions/context-ring.js")
    assert "from '../_vendored/data/poll/poll.js'" in code and code.count("startPoll(") == 1
    assert not re.search(r"setTimeout|setInterval|visibilitychange", code), "the ring keeps its own timer"


def test_read_json_or_separates_missing_corrupt_and_wrong_shape(tmp_path, caplog) -> None:
    assert read_json_or(tmp_path / "none.json", {"d": 1}, "x") == {"d": 1} and not caplog.records
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text('{"a": 1}', encoding="utf-8")
    bad.write_text("{nope", encoding="utf-8")
    assert read_json_or(good, {}, "x", expect=dict) == {"a": 1}
    assert read_json_or(good, [], "x", expect=list) == []
    assert read_json_or(bad, {}, "thing", expect=dict) == {} and "thing unreadable" in caplog.text
