"""The chief tick's autopilot step: when a pass runs, and what the bells leave to it."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from app.webapp.chief_doorbell import scan_pending
from src.chief.autopilot import RECHECK_SECONDS, AutopilotCheck


def _cfg(tmp_path: Path, mode: str = "on") -> SimpleNamespace:
    return SimpleNamespace(chief_autopilot=mode, chief_inbox_dir=str(tmp_path),
                           chief_plan_file=str(tmp_path / "plan.json"), fleet_config_dir="copilot")


def _event(inbox: Path, kind: str) -> str:
    name = f"{int(time.time() * 1000)}-{kind}.json"
    (inbox / name).write_text(json.dumps({"kind": kind}), encoding="utf-8")
    return name


class _Verb:
    def __init__(self, *answers: tuple) -> None:
        self.answers = list(answers)
        self.calls: list = []

    def __call__(self, _folder: str, args: list, chief_sid: str) -> tuple:
        self.calls.append((args, chief_sid))
        return self.answers.pop(0) if self.answers else (0, "AUTOPILOT=done closed=0 left=0 unknown=0", "")


def test_a_pass_runs_for_new_worker_mail_or_idle_slots_only(tmp_path: Path) -> None:
    verb, clock = _Verb(), [0.0]
    check = AutopilotCheck(clock=lambda: clock[0], run=verb)
    assert check.step(_cfg(tmp_path, "off")) == "off"
    assert check.step(_cfg(tmp_path)) == "quiet"
    _event(tmp_path, "job-failed")
    assert check.step(_cfg(tmp_path)) == "quiet"
    _event(tmp_path, "turn-end")
    assert (check.step(_cfg(tmp_path)), check.step(_cfg(tmp_path))) == ("done", "quiet")
    check.note_reading((2, 1), "chief-1")
    assert check.step(_cfg(tmp_path, "dry-run")) == "done"
    assert verb.calls[-1][0][0] == "autopilot" and verb.calls[-1][0][-1] == "--dry-run"
    assert verb.calls[-1][1] == "chief-1"
    assert check.step(_cfg(tmp_path)) == "quiet"
    clock[0] = RECHECK_SECONDS
    assert check.step(_cfg(tmp_path)) == "done"


def test_a_failed_pass_is_unknown_and_retried_later(tmp_path: Path) -> None:
    verb = _Verb((1, "AUTOPILOT=done closed=0 left=0 unknown=1", ""), (2, "", "boom"))
    clock = [0.0]
    check = AutopilotCheck(clock=lambda: clock[0], run=verb)
    _event(tmp_path, "session-end")
    assert check.step(_cfg(tmp_path)) == "unknown"
    assert check.step(_cfg(tmp_path)) == "quiet"
    clock[0] = RECHECK_SECONDS
    assert check.step(_cfg(tmp_path)) == "unknown"


def test_the_bells_wait_for_the_pass_only_with_the_switch_on(tmp_path: Path) -> None:
    check = AutopilotCheck(run=_Verb())
    _event(tmp_path, "turn-end")
    _event(tmp_path, "job-failed")

    def pending(mode: str) -> int:
        cfg = _cfg(tmp_path, mode)
        now_ms = int(time.time() * 1000)
        return scan_pending(tmp_path, now_ms, hold=lambda names: check.held_events(cfg, names, now_ms)).count

    assert (pending("off"), pending("dry-run"), pending("on")) == (2, 2, 1)
    assert check.holds_slot_ring(_cfg(tmp_path), (1, 1)) is True
    check.note_reading((1, 1), None)
    check.step(_cfg(tmp_path))
    # The pass has seen the event and left the slots idle: both ring as before.
    assert pending("on") == 2
    assert check.holds_slot_ring(_cfg(tmp_path), (1, 1)) is False
