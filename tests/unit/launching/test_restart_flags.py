"""build_flags_for_restart: a session's own launch flags, pinned to its conversation."""

from __future__ import annotations

import pytest

from src.launching.flags import build_flags_for_restart

CONVERSATION = "11111111-2222-3333-4444-555555555555"


@pytest.mark.parametrize("old, expected", [
    pytest.param("", "", id="no-flags"),
    pytest.param("--model m1 --effort high --autopilot", "--model m1 --effort high --autopilot", id="kept"),
    pytest.param('-i "first prompt" --model m1', "--model m1", id="prompt-dropped"),
    pytest.param('--interactive "first prompt" --autopilot', "--autopilot", id="long-prompt-flag-dropped"),
    pytest.param("--resume older --model m1", "--model m1", id="old-resume-id-dropped"),
    pytest.param("--resume=older --model m1", "--model m1", id="old-resume-equals-dropped"),
    pytest.param("--resume --autopilot", "--autopilot", id="bare-picker-resume-keeps-the-next-flag"),
    pytest.param('--allow-all --resume older -i "a b c"', "--allow-all", id="several"),
])
def test_old_flags_become_a_pinned_resume(old, expected):
    flags = build_flags_for_restart("copilot", old, CONVERSATION)
    assert flags == f"--resume {CONVERSATION} {expected}".strip()
