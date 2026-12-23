"""A Copilot session's model, context figure and readiness for ``/model``,
read the way :mod:`src.session_view.conversation.copilot_session` reads them.

The screens are Copilot CLI 1.0.114's own rows, captured live in a throwaway
session (120 and 46 columns)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.session_view.conversation import copilot_session as cs

RULE = "─" * 120
IDLE = [
    " ● Model changed from GitHub Copilot • GPT-6 Luna (medium) to GitHub Copilot • MAI Code 2 Flash (medium) for this",
    "   session",
    " [⎇ master%]                                Plan: 459/1500 (30% used) · Run on: This computer ctrl+e change environment",
    RULE,
    "❯",
    RULE,
    " ← open sidebar · Interactive · Manual Approval · / commands    · space hold to record MAI Code 2 Flash · Medium · (3%)",
    "", "",
]
WORKING = IDLE[:-3] + [
    " ○ Working ctrl+c interrupt                                                                 GPT-6 Luna · Medium · (11%)",
]
# 46 columns: the status line is cut before its figure.
NARROW = ["─" * 46, "❯", "─" * 46, " Interactive            MAI Code 2 Flash · M…"]
TYPED = IDLE[:4] + ["❯ fix the tests"] + IDLE[5:]
# Copilot CLI 1.0.129 at 51 columns, a phone in portrait: the status line is
# cut before its "(N%)" and the credits cell wraps over two rows.
PORTRAIT = [
    "  Plan: 402/1500 (26%  · Session: 0.57 AIC  · YOLO",
    "  used)                  used",
    "─" * 51,
    "❯",
    "─" * 51,
    " Autopilot · Allow All  · MAI Code 2 Flash · Medi…",
    "", "",
]
# The /model picker's search row is drawn like the prompt.
PICKER = [
    " ──────────────────────────",
    " ❯  Search models…",
    " ──────────────────────────",
    " ↑/↓ to navigate · ←/→ routing profile · tab context window · shift+tab group: recommended · ctrl+r rescan providers ·",
    " enter to select · esc to cancel",
]


@pytest.mark.parametrize("lines,expected", [
    (IDLE, 3),
    (WORKING, 11),
    (NARROW, None),
    ([], None),
    ([" Plan: 459/1500 (30% used)"], None),
    # The two-row footer: the figure stays on the bottom row.
    ([" Plan: 26.957/35.100 (76% used) · Session: 15.99 AIC used · YOLO", RULE, "> ", RULE,
      " GPT-6 Luna · Extra High · (9%)", ""], 9),
    # The same footer wrapped over two rows: the percent is a row of its own.
    ([" +0 Plan: 27.448/35.100 · Session: 39.74 · YOLO", " -0 (78% used) AIC used", RULE, "> ", RULE,
      " GPT-6 Luna · Extra High", " (9%)", ""], 9),
    # A figure alone on a row with no input box above it is conversation text.
    ([" ● Done.", " (9%)"], None),
    ([RULE, "> ", RULE, " Plan: 27.448/35.100", " (78% used)"], None),
])
def test_context_percent_is_the_status_lines_own_figure(lines, expected):
    assert cs.context_percent(lines) == expected


@pytest.mark.parametrize("lines,fragment", [
    (IDLE, None),
    (NARROW, None),
    (WORKING, "working"),
    (TYPED, "holds text"),
    (PICKER, "menu is open"),
    (IDLE[:3], "isn't at its prompt"),
    ([], "can't see"),
])
def test_switch_refusal(lines, fragment):
    reason = cs.switch_refusal(lines)
    assert (reason is None) if fragment is None else (fragment in reason)


def _event(kind: str, **data) -> str:
    return json.dumps({"type": kind, "data": data}) + "\n"


def session_start(own: str) -> str:
    """The ``session.start`` record naming the session's own id."""
    return _event("session.start", sessionId=own, selectedModel="mai-code-2-flash")


def usage_record(source: str, prompt_tokens: int, nano_aiu: int, at: str,
                 max_prompt: int = 922000) -> str:
    """One model call as Copilot CLI 1.0.129 records it, trimmed to the fields read."""
    return json.dumps({"type": "session.usage_record", "timestamp": at, "data": {"usage": {
        "accounting": {"sourceSessionId": source},
        "copilotUsage": {"totalNanoAiu": nano_aiu},
        "inputTokens": prompt_tokens, "outputTokens": 300, "maxPromptTokens": max_prompt,
    }}}) + "\n"


def _compaction(at: str) -> str:
    return json.dumps({"type": "session.compaction_complete", "data": {"success": True},
                       "timestamp": at}) + "\n"


def test_the_event_log_estimates_the_context_and_totals_the_credits(tmp_path: Path):
    """The percent is the session's own last prompt over its prompt limit (a
    sub-agent's call is another window); the credits add every call up,
    sub-agents' included, as Copilot's footer does."""
    log = tmp_path / "events.jsonl"
    log.write_text(session_start("own") + usage_record("own", 31876, 144077000, "2026-12-19T10:00:00Z")
                   + usage_record("own", 40849, 428401000, "2026-12-19T10:05:00Z")
                   + usage_record("sub", 900000, 41145000, "2026-12-19T10:06:00Z"), encoding="utf-8")
    assert cs.log_usage(log) == cs.LogUsage(None, 4, 0.61)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(usage_record("own", 461000, 0, "2026-12-19T10:07:00Z"))
    assert cs.log_usage(log).percent == 50


def test_a_compaction_after_the_last_prompt_leaves_no_estimate(tmp_path: Path):
    log = tmp_path / "events.jsonl"
    log.write_text(session_start("own") + usage_record("own", 92200, 1000000000, "2026-12-19T10:00:00Z")
                   + _compaction("2026-12-19T10:01:00Z"), encoding="utf-8")
    usage = cs.log_usage(log)
    assert (usage.percent, usage.ai_credits) == (None, 1.0)
    assert usage.compacted_at is not None
    with log.open("a", encoding="utf-8") as fh:
        fh.write(usage_record("own", 9220, 0, "2026-12-19T10:02:00Z"))
    assert cs.log_usage(log).percent == 1


def test_a_log_without_usage_records_reads_unknown(tmp_path: Path):
    log = tmp_path / "events.jsonl"
    log.write_text(session_start("own"), encoding="utf-8")
    assert cs.log_usage(log) == cs.LogUsage(None, None, None)
    assert cs.log_usage(None) == cs.LogUsage(None, None, None)


def test_current_model_is_the_newest_record_and_reads_only_what_was_appended(tmp_path: Path):
    log = tmp_path / "events.jsonl"
    log.write_text(_event("session.start", selectedModel="gpt-6-luna")
                   + _event("user.message", content="hi"), encoding="utf-8")
    assert cs.current_model(log) == "gpt-6-luna"
    with log.open("a", encoding="utf-8") as fh:
        fh.write(_event("session.model_change", newModel="mai-code-2-flash"))
        # A torn line is left for the next read.
        fh.write('{"type": "session.model_change", "data": {"newModel": "au')
    assert cs.current_model(log) == "mai-code-2-flash"
    with log.open("a", encoding="utf-8") as fh:
        fh.write('to"}}\n')
    assert cs.current_model(log) == "auto"
    assert cs.current_model(tmp_path / "missing.jsonl") is None
    assert cs.current_model(None) is None


def test_a_subagents_model_change_does_not_relabel_the_parent(tmp_path: Path):
    log = tmp_path / "events.jsonl"
    log.write_text(_event("session.start", selectedModel="mai-code-2-flash")
                   + _event("session.model_change", newModel="gpt-6-luna", source="agent"),
                   encoding="utf-8")
    assert cs.current_model(log) == "mai-code-2-flash"
    with log.open("a", encoding="utf-8") as fh:
        # A missing source and a real switch keep counting, and one after an
        # agent change still wins.
        fh.write(_event("session.model_change", newModel="auto"))
        fh.write(_event("session.model_change", newModel="gpt-6-luna", source="agent"))
    assert cs.current_model(log) == "auto"
    with log.open("a", encoding="utf-8") as fh:
        fh.write(_event("session.model_change", newModel="mai-code-2-flash", source="model_command"))
        fh.write(_event("session.model_change", newModel="gpt-6-luna", source="agent"))
    assert cs.current_model(log) == "mai-code-2-flash"


def test_event_log_lookups_are_cached(monkeypatch, tmp_path: Path):
    calls = []
    found = {"s-hit": tmp_path / "events.jsonl", "s-miss": None}

    def fake_find(session):
        calls.append(session["session_id"])
        return found[session["session_id"]]

    monkeypatch.setattr(cs.transcript_locate, "find_copilot_transcript", fake_find)
    cs._logs.clear()
    for _ in range(3):
        assert cs.event_log({"session_id": "s-hit"}) == found["s-hit"]
        assert cs.event_log({"session_id": "s-miss"}) is None
    assert calls == ["s-hit", "s-miss"]
    # A switch looks again past a cached miss: the first prompt may just have written it.
    cs.event_log({"session_id": "s-miss"}, fresh=True)
    cs.event_log({"session_id": "s-hit"}, fresh=True)
    assert calls == ["s-hit", "s-miss", "s-miss"]
