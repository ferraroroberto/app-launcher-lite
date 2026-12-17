"""Copilot's plan-approval dialog: found in the event log, read off the screen,
shown on the Board card and answered by its option's text.

The screens are what Copilot CLI 1.0.128 painted in a live plan-mode probe:
the recommended option is listed first, so the digit of "Accept ... Interactive"
moves between runs (1 in one, 3 in the other), a digit only moves the cursor and
Enter submits, and "Suggest changes" turns into the typed note.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest

from src.board import card_status as cs
from src.board.card_summary import TurnFacts, compose, facts_from_text, plan_of
from src.session_view import plan_review
from src.transcript_flavors.copilot_plan import SUMMARY_CAP, PendingPlan, pending_plan

SUMMARY = "- Check hello.txt doesn't already exist\n- Create hello.txt containing `hi`"
BULLETS = [
    "│  - Check hello.txt doesn't already exist in repo root                     │",
    "│  - Create hello.txt containing  hi                                        │",
    "│                                                                           │",
]
HINT = "│ ↑/↓ to navigate · enter to select · ctrl+e to show full plan · esc to cancel │"


def _dialog(options: List[str]) -> List[str]:
    return [
        "╭───────────────────────────────────────────────────────────────────────────╮",
        "│ Plan Ready for Review                                                     │",
        "│ ───────────────────────────────────────────────────────────────────────── │",
        *BULLETS, *options, HINT,
        "╰───────────────────────────────────────────────────────────────────────────╯",
    ]


# Run 1: the model recommended the interactive accept, so it is listed first.
ACCEPT_FIRST = _dialog([
    "│ ❯ 1. Accept plan and continue in Interactive execution mode (Manual Approval)  │",
    "│   (recommended)                                                           │",
    "│   2. Accept plan and continue in Autopilot execution mode                 │",
    "│   3. Exit to Interactive execution mode without running the plan          │",
    "│   4. Suggest changes                                                      │",
    "│                                                                           │",
])
# Run 3: the model recommended exiting without running the plan; the numbers moved.
EXIT_FIRST = _dialog([
    "│ ❯1. Exit to Interactive execution mode without running the plan           │",
    "│  (recommended)                                                            │",
    "│   2. Accept plan and continue in Autopilot execution mode                 │",
    "│   3. Accept plan and continue in Interactive execution mode (Manual Approval)  │",
    "│   4. Suggest changes                                                      │",
    "│                                                                           │",
])
PROMPT_SCREEN = ["❯ ", "← open sidebar · Interactive · Manual Approval · / commands"]


def _with(screen: List[str], old: str, new: str) -> List[str]:
    return [line.replace(old, new) for line in screen]


# ------------------------------------------------------------------ the screen


def test_the_accept_option_is_found_by_its_text_wherever_the_model_listed_it():
    first = plan_review.parse_prompt(ACCEPT_FIRST)
    assert (first.approve_key, first.refine_key, first.selected) == ("1", "4", "1")
    assert first.options[0][1].endswith("(Manual Approval) (recommended)")  # the wrapped label is whole

    moved = plan_review.parse_prompt(EXIT_FIRST)
    assert (moved.approve_key, moved.refine_key, moved.selected) == ("3", "4", "1")
    assert plan_review.approve_keys(moved) == [("3", True)]


def test_the_autopilot_accept_is_never_the_approval():
    only_autopilot = _dialog([
        "│ ❯ 1. Accept plan and continue in Autopilot execution mode                 │",
        "│   2. Suggest changes                                                      │",
    ])
    assert plan_review.parse_prompt(only_autopilot).approve_key == ""


def test_the_cursor_and_the_typed_note_are_read_back():
    on_refine = plan_review.parse_prompt(_with(_with(
        ACCEPT_FIRST, "❯ 1.", "  1."), "  4. Suggest changes", "❯ 4. Suggest changes"))
    assert on_refine.selected == "4"
    typed = plan_review.parse_prompt(_with(
        _with(ACCEPT_FIRST, "❯ 1.", "  1."), "  4. Suggest changes", "❯ 4. Also add a second line"))
    assert (typed.selected, typed.refine_key) == ("4", "")  # the label became the note


def test_a_numbered_line_in_the_plan_is_not_an_option():
    plan = ["│  1. Create the file                                                       │"]
    screen = _dialog(["│ ❯ 1. Accept plan and continue in Interactive execution mode               │",
                      "│   2. Suggest changes                                                      │"])
    screen[3:3] = plan + ["│                                                                           │"]
    parsed = plan_review.parse_prompt(screen)
    assert [d for d, _ in parsed.options] == ["1", "2"]
    assert parsed.approve_key == "1"


def test_a_screen_without_the_dialog_reads_as_not_showing():
    assert plan_review.parse_prompt(PROMPT_SCREEN) is None
    assert plan_review.parse_prompt([]) is None
    assert plan_review.parse_prompt(_dialog([])) is None


def test_a_note_is_one_printable_line_within_the_cap():
    assert plan_review.clean_note("  add a\nsecond\tline \x1b[A ") == "add a second line [A"
    assert plan_review.clean_note("   ") == ""
    assert plan_review.clean_note("x" * (plan_review.NOTE_MAX + 1)) == ""
    assert plan_review.note_keys("go") == [("go", True)]
    assert plan_review.refine_cursor_keys(plan_review.parse_prompt(ACCEPT_FIRST)) == [("4", False)]


# ----------------------------------------------------------------- the event log


def _event(kind: str, **data: Any) -> str:
    return json.dumps({"type": kind, "data": data})


def _plan_call(call: str = "c1", summary: str = SUMMARY, **extra: Any) -> str:
    return _event("tool.execution_start", toolCallId=call, toolName="exit_plan_mode",
                  arguments={"summary": summary, "recommendedAction": "interactive"}, **extra)


def _tail(*lines: str) -> str:
    return "\n".join(lines)


def test_a_call_with_no_answer_is_the_plan_waiting():
    waiting = pending_plan(_tail(_event("user.message", content="plan it"), _plan_call()))
    assert waiting == PendingPlan(call_id="c1", summary=SUMMARY)


@pytest.mark.parametrize("closing", [
    _event("human_response.recorded", toolCallId="c1", response={"responseKind": "exit_plan_mode"}),
    _event("tool.execution_complete", toolCallId="c1"),
    _event("user.message", content="never mind"),
    _event("abort"),
])
def test_an_answered_or_overtaken_plan_is_not_waiting(closing: str):
    assert pending_plan(_tail(_plan_call(), closing)) is None


def test_what_the_log_cannot_pin_to_one_call_is_not_offered():
    assert pending_plan(_tail(_plan_call("a"), _plan_call("b"))) is None
    assert pending_plan(_tail(_plan_call(parentToolCallId="agent-1"))) is None  # a sub-agent's own call
    assert pending_plan("not json\n" + _plan_call()) == PendingPlan("c1", SUMMARY)  # a torn first line
    assert pending_plan("") is None


def test_a_long_summary_is_cut_for_the_card():
    waiting = pending_plan(_plan_call(summary="- " + "word " * 400))
    assert len(waiting.summary) == SUMMARY_CAP and waiting.summary.endswith("…")


# --------------------------------------------------------------------- the card


def test_a_waiting_plan_reads_on_the_card_and_yields_to_what_the_screen_shows():
    facts = facts_from_text(_tail(_event("user.message", content="x"), _plan_call()))
    assert facts.plan.call_id == "c1"
    summary = compose(cs.AWAITING_DECISION, facts)
    assert summary["line"] == "Plan ready for your review"
    assert summary["needs"] == "- Check hello.txt doesn't already exist - Create hello.txt containing `hi`"
    assert plan_of(cs.AWAITING_DECISION, facts) == {"id": "c1", "summary": SUMMARY}
    assert plan_of(cs.IDLE_FINISHED, facts) is None
    assert plan_of(cs.AWAITING_DECISION, TurnFacts(plan=facts.plan, question="Which one?")) is None
    assert plan_of(cs.AWAITING_DECISION, None) is None


def test_a_working_lane_stopped_on_its_plan_moves_to_your_turn(monkeypatch):
    from src.board import sessions

    facts = TurnFacts(plan=PendingPlan("c1", SUMMARY))
    monkeypatch.setattr(sessions.card_summary, "turn_facts", lambda _path: facts)
    sess = {"agent": "copilot", "session_id": "s1"}
    assert sessions._parked_on_prompt(sess, {"transcript_path": "x"}, cs.WORKING) is True
    assert sessions._parked_on_prompt(sess, {"transcript_path": "x"}, cs.IDLE) is False


# --------------------------------------------------------------------- the route


class _Screen:
    """A terminal whose dialog follows the keys typed into it."""

    def __init__(self, lines: List[str]) -> None:
        self.lines = lines
        self.typed: List[Any] = []
        self.log_closes = True


@pytest.fixture
def plan_route(webapp_client, monkeypatch, tmp_path):
    from app.webapp.routers import session_plan_review as router
    from src import middleware

    monkeypatch.setattr(middleware.trust, "LOOPBACK_HOSTS",
                        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}))
    monkeypatch.setattr(router, "_POLL_S", 0.001)
    monkeypatch.setattr(router, "_CONFIRM_S", 0.05)
    monkeypatch.setattr(router, "_CURSOR_S", 0.05)
    log = tmp_path / "events.jsonl"
    log.write_text(_tail(_event("user.message", content="x"), _plan_call()), encoding="utf-8")
    term = _Screen(ACCEPT_FIRST)
    state: Dict[str, Any] = {"session": {"session_id": "s1", "kind": "pty", "rows": 40, "cols": 120}}

    async def source(sid, cfg):
        if state["session"] is None:
            return "session_not_found", None, None, "", "", None
        return None, "copilot", log, "copilot", "", state["session"]

    async def screen(cfg, session):
        return term.lines

    async def fake_pty(port, sid, keys):
        term.typed.append(keys)
        if keys == [("4", False)]:  # the digit moves the cursor onto Suggest changes
            term.lines = _with(_with(term.lines, "❯ 1.", "  1."), "  4. Suggest", "❯ 4. Suggest")
        elif term.log_closes and keys[0][1]:  # Enter submits: Copilot records the answer
            log.write_text(log.read_text() + "\n" + _event("human_response.recorded", toolCallId="c1"),
                           encoding="utf-8")

    monkeypatch.setattr(router, "resolve_source", source)
    monkeypatch.setattr(router, "_copilot_screen", screen)
    monkeypatch.setattr(router, "_type_into_pty", fake_pty)
    return webapp_client[0], term, state


def _post(client, **body: Any):
    return client.post("/api/claude-code/sessions/s1/plan-review", json={"call_id": "c1", **body})


def test_the_plan_route_is_passkey_gated():
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/claude-code/sessions/abc/plan-review") == "passkey"


def test_approve_types_the_accept_options_digit_and_enter(plan_route):
    client, term, _ = plan_route
    term.lines = EXIT_FIRST  # the accept is 3 here, not 1

    res = _post(client, action="approve")

    assert res.status_code == 200
    assert res.json() == {"ok": True, "action": "approve", "confirmed": True}
    assert term.typed == [[("3", True)]]


def test_refine_moves_the_cursor_then_types_the_note(plan_route):
    client, term, _ = plan_route

    res = _post(client, action="refine", note="Also add a second line")

    assert res.status_code == 200 and res.json()["confirmed"] is True
    assert term.typed == [[("4", False)], [("Also add a second line", True)]]


def test_an_unconfirmed_answer_says_so(plan_route):
    client, term, _ = plan_route
    term.log_closes = False
    assert _post(client, action="approve").json() == {"ok": True, "action": "approve", "confirmed": False}


@pytest.mark.parametrize("body, status", [
    ({"action": "dance"}, 400),
    ({"action": "refine", "note": "   "}, 400),
    ({"action": "approve", "call_id": ""}, 400),
])
def test_a_malformed_request_types_nothing(plan_route, body, status):
    client, term, _ = plan_route
    res = client.post("/api/claude-code/sessions/s1/plan-review", json={"call_id": "c1", **body})
    assert res.status_code == status and term.typed == []


def test_nothing_is_typed_unless_this_exact_plan_is_waiting_and_showing(plan_route):
    client, term, state = plan_route
    assert _post(client, action="approve", call_id="other").status_code == 409

    term.lines = PROMPT_SCREEN  # the dialog is not on the screen
    res = _post(client, action="approve")
    assert res.status_code == 409 and "doesn't show the plan's options" in res.json()["detail"]

    term.lines = ACCEPT_FIRST
    state["session"] = {**state["session"], "kind": "remote"}
    assert _post(client, action="approve").status_code == 409
    state["session"] = None
    assert _post(client, action="approve").status_code == 409
    assert term.typed == []


def test_a_refine_whose_cursor_never_lands_types_no_note(plan_route, monkeypatch):
    from app.webapp.routers import session_plan_review as router
    client, term, _ = plan_route

    async def stuck(port, sid, keys):
        term.typed.append(keys)  # the screen never moves

    monkeypatch.setattr(router, "_type_into_pty", stuck)
    res = _post(client, action="refine", note="more tests")
    assert res.status_code == 502
    assert term.typed == [[("4", False)]]
