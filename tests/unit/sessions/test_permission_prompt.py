"""Copilot's tool-permission dialog: found in the event log, read off the screen,
shown on the Board card and answered by its option's text.

The screens are what Copilot CLI 1.0.128 painted in a live probe: the options
move ("don't ask again" is absent when a call cannot be approved for the
session), a digit on Yes answers at once, a digit on No only moves the cursor
and Enter on it denies, and a terminal too short for the dialog shows only Yes.
"""

from __future__ import annotations

import json
from typing import Any, List

import pytest

from src.board.cards import card_status as cs
from src.board.cards.card_summary import (
    TurnFacts,
    compose,
    facts_from_text,
    permission_of,
    plan_of,
)
from src.session_view.screen import permission_prompt
from src.transcript_flavors.copilot_permission import (
    PendingPermission,
    open_permissions,
    pending_permission,
)
from src.transcript_flavors.copilot_plan import PendingPlan
from tests._pc_trust import treat_testclient_as_pc
from tests.unit.sessions import _dialog_route

TOP = "╭──────────────────────────────────────────────────────────────────────────────╮"
RULE = "│ ──────────────────────────────────────────────────────────────────────────── │"
BLANK = "│                                                                              │"
HINT = "│ ↑/↓ to navigate · enter to select · esc to cancel                            │"
BOTTOM = "╰──────────────────────────────────────────────────────────────────────────────╯"


def _dialog(title: str, body: List[str], question: str, options: List[str], hint: str = HINT) -> List[str]:
    return [
        "! Run the requested Python command · awaiting approval", TOP,
        f"│ {title:<76} │", RULE, *[f"│ {line:<76} │" for line in body], BLANK,
        f"│ {question:<76} │", BLANK, *[f"│ {line:<76} │" for line in options], BLANK, hint, BOTTOM,
    ]


SHELL_BODY = ["╭──────────────────────────────────────────────────────────────────────────╮",
              "│ python -c \"open('ran.txt','w').write('x')\"                                │",
              "╰──────────────────────────────────────────────────────────────────────────╯"]
SHELL = _dialog("Run the requested Python command", SHELL_BODY, "Do you want to run this command?", [
    "❯ 1. Yes",
    "  2. Yes, and don't ask again for `python` in this directory (~\\AppData\\...\\work)",
    "  3. No, and tell Copilot what to do differently (Esc to stop)",
])
# A call that cannot be approved for the session offers only Yes and No: No is 2.
NO_SESSION_ROW = _dialog("Run the requested Python command", SHELL_BODY, "Do you want to run this command?", [
    "❯ 1. Yes",
    "  2. No, and tell Copilot what to do differently (Esc to stop)",
])
FILE = _dialog("Create file", ["<work>\\w_fe"], "Do you want to create <work>\\w_fe\\hello.txt?", [
    "❯ 1. Yes",
    "  2. Yes, and don't ask again for file operations when in this directory (~\\...\\w_fe)",
    "  3. No, and tell Copilot what to do differently (Esc to stop)",
])
URL = _dialog("Fetch content from this URL.", ["Copilot is attempting to access the following URL:"],
              "Do you want to allow this access?", [
    "❯ 1. Yes",
    "  2. Yes, and approve all URLs from \"https://example.com\" for this session (including after resume)",
    "  3. Yes, and approve all URLs from \"https://example.com\" permanently",
    "  4. Yes, and approve \"https://*.example.com\" and its subdomains for this session",
    "  5. No, and tell Copilot what to do differently (Esc to stop)",
])
# A 12-row terminal scrolls the dialog: only the first option fits.
SHORT = ["╭──────────────────────────────────────────────────────────────────────────────╮",
         "│ Run the requested Python command                                             │", RULE,
         "│ Do you want to run this command?                                             │",
         "│ ❯ 1. Yes                                                                     │",
         "│ ↑/↓ to navigate · pgup/pgdn view 1 more to approve · enter to select        │", BOTTOM]
PROMPT_SCREEN = ["❯ ", "← open sidebar · Interactive · Manual Approval · / commands"]
PLAN_DIALOG = [
    TOP, "│ Plan Ready for Review                                                        │", RULE,
    "│ ❯ 1. Accept plan and continue in Interactive execution mode                  │",
    "│   2. Suggest changes                                                         │",
    "│ ↑/↓ to navigate · enter to select · ctrl+e to show full plan · esc to cancel │", BOTTOM,
]


def _with(screen: List[str], old: str, new: str) -> List[str]:
    return [line.replace(old, new) for line in screen]


# ------------------------------------------------------------------ the screen


def test_yes_and_no_are_found_by_their_text_wherever_the_numbers_fell():
    shell = permission_prompt.parse_prompt(SHELL)
    assert (shell.title, shell.allow_key, shell.deny_key, shell.selected) == (
        "Run the requested Python command", "1", "3", "1")
    assert permission_prompt.parse_prompt(NO_SESSION_ROW).deny_key == "2"
    assert permission_prompt.parse_prompt(FILE).title == "Create file"
    url = permission_prompt.parse_prompt(URL)
    assert (url.allow_key, url.deny_key, len(url.options)) == ("1", "5", 5)


def test_the_widening_rows_are_never_the_allow():
    only_widening = _dialog("Create file", [], "Do you want to create it?", [
        "❯ 1. Yes, and don't ask again for file operations when in this directory (~)",
        "  2. No, and tell Copilot what to do differently (Esc to stop)",
    ])
    assert permission_prompt.parse_prompt(only_widening).allow_key == ""


def test_a_terminal_too_short_for_the_dialog_shows_no_deny():
    short = permission_prompt.parse_prompt(SHORT)
    assert (short.allow_key, short.deny_key) == ("1", "")


def test_the_cursor_is_read_back_after_the_digit_moves_it():
    on_no = permission_prompt.parse_prompt(_with(_with(SHELL, "❯ 1.", "  1."), "  3. No", "❯ 3. No"))
    assert on_no.selected == "3"


def test_the_dialog_is_tied_to_the_request_by_its_title():
    prompt = permission_prompt.parse_prompt(SHELL)
    assert permission_prompt.shows(prompt, "Run the requested Python command")
    assert permission_prompt.shows(prompt, "Run the requested Python command in the repo")  # a wrapped title
    assert not permission_prompt.shows(prompt, "Create file")
    assert not permission_prompt.shows(prompt, "")


@pytest.mark.parametrize("screen", [PROMPT_SCREEN, [], PLAN_DIALOG[:2]])
def test_a_screen_without_the_dialog_reads_as_not_showing(screen: List[str]):
    assert permission_prompt.parse_prompt(screen) is None


def test_the_key_sequences_are_digits_and_a_bare_enter():
    prompt = permission_prompt.parse_prompt(SHELL)
    assert permission_prompt.allow_keys(prompt) == [("1", False)]  # a digit alone answers: no Enter behind it
    assert permission_prompt.deny_cursor_keys(prompt) == [("3", False)]
    assert permission_prompt.deny_submit_keys() == [("\r", False)]


# ----------------------------------------------------------------- the event log


def _event(kind: str, **data: Any) -> str:
    return json.dumps({"type": kind, "data": data})


def _ask(request: str = "r1", **extra: Any) -> str:
    return _event("permission.requested", requestId=request, permissionRequest={
        "kind": "shell", "intention": "Run the requested Python command",
        "fullCommandText": "rm -rf secret", **extra})


def _done(request: str = "r1") -> str:
    return _event("permission.completed", requestId=request, result={"kind": "approved"})


def _tail(*lines: str) -> str:
    return "\n".join(lines)


def test_a_request_with_no_answer_is_the_one_waiting():
    waiting = pending_permission(_tail(_event("user.message", content="go"), _ask()))
    assert waiting == PendingPermission("r1", "Run the requested Python command", "Run the requested Python command")


@pytest.mark.parametrize("closing", [_done(), _event("user.message", content="never mind"), _event("abort")])
def test_an_answered_or_overtaken_request_is_not_waiting(closing: str):
    assert pending_permission(_tail(_ask(), closing)) is None


def test_a_sub_agents_prompt_leaves_the_request_waiting():
    prompt = {**json.loads(_event("user.message", content="look around")), "agentId": "agent-1"}
    assert pending_permission(_tail(_ask(), json.dumps(prompt))).request_id == "r1"


def test_only_the_request_that_was_answered_closes():
    assert [w.request_id for w in open_permissions(_tail(_ask("a"), _ask("b"), _done("a")))] == ["b"]
    assert pending_permission(_tail(_ask("a"), _ask("b"))) is None  # two open: nothing says which is on the screen
    assert pending_permission("not json\n" + _ask()).request_id == "r1"  # a torn first line
    assert pending_permission("") is None


def test_a_request_the_log_cannot_read_claims_nothing():
    unreadable = _event("permission.requested", requestId="r2", permissionRequest="odd")
    assert pending_permission(_tail(_ask(), unreadable)) is None


def test_the_card_says_what_it_asks_without_a_path_or_a_command_line():
    write = _event("permission.requested", requestId="r3", permissionRequest={
        "kind": "write", "intention": "Create file", "fileName": "C:\\secret\\dir\\notes.txt"})
    assert pending_permission(write).what == "Create file notes.txt"
    assert "rm -rf" not in pending_permission(_ask()).what


# --------------------------------------------------------------------- the card


def test_a_waiting_request_reads_on_the_card_and_yields_to_a_question():
    facts = facts_from_text(_tail(_event("user.message", content="x"), _ask()))
    assert compose(cs.WORKING, facts)["line"] == "Waiting for permission: Run the requested Python command"
    assert permission_of(cs.WORKING, facts) == {
        "id": "r1", "what": "Run the requested Python command"}
    assert permission_of(cs.IDLE_FINISHED, facts) is None
    assert permission_of(cs.WORKING, TurnFacts(permission_request=facts.permission_request, question="Which?")) is None
    assert permission_of(cs.WORKING, None) is None
    # a plan waiting on the same turn is not what the screen shows either
    assert plan_of(cs.WORKING, TurnFacts(plan=PendingPlan("c1", "- go"), permission="x")) is None


def test_two_open_requests_show_the_line_but_offer_no_tap():
    facts = facts_from_text(_tail(_ask("a"), _ask("b")))
    assert facts.permission and facts.permission_request is None
    assert permission_of(cs.WORKING, facts) is None


# --------------------------------------------------------------------- the route


@pytest.fixture
def permission_route(webapp_client, monkeypatch, tmp_path):
    from app.webapp.routers.sessions import session_permission as router
    from app.webapp.routers.sessions import session_plan_review as plan_router

    treat_testclient_as_pc(monkeypatch)
    monkeypatch.setattr(plan_router, "_POLL_S", 0.001)
    monkeypatch.setattr(router, "_CONFIRM_S", 0.05)
    monkeypatch.setattr(router, "_CURSOR_S", 0.05)
    log = tmp_path / "events.jsonl"
    log.write_text(_tail(_event("user.message", content="x"), _ask()), encoding="utf-8")
    term, state = _dialog_route.wire(monkeypatch, router, log, SHELL)

    async def fake_pty(port, sid, keys):
        term.typed.append(keys)
        if keys in ([("2", False)], [("3", False)]) and f"  {keys[0][0]}. No" in "".join(term.lines):
            # the digit moves the cursor onto No
            term.lines = _with(_with(term.lines, "❯ 1.", "  1."), f"  {keys[0][0]}. No", f"❯ {keys[0][0]}. No")
        elif term.log_closes and keys in ([("1", False)], [("\r", False)]):  # Copilot records the answer
            log.write_text(log.read_text() + "\n" + _done(), encoding="utf-8")

    monkeypatch.setattr(router, "_type_into_pty", fake_pty)
    return webapp_client[0], term, state


def _post(client, **body: Any):
    return client.post("/api/claude-code/sessions/s1/permission", json={"request_id": "r1", **body})


def test_the_permission_route_is_passkey_gated():
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/claude-code/sessions/abc/permission") == "passkey"


def test_allow_types_the_yes_digit_alone(permission_route):
    client, term, _ = permission_route
    res = _post(client, action="allow")
    assert res.status_code == 200
    assert res.json() == {"ok": True, "action": "allow", "confirmed": True}
    assert term.typed == [[("1", False)]]  # an Enter behind it would answer the next prompt


def test_deny_moves_the_cursor_onto_no_then_presses_enter(permission_route):
    client, term, _ = permission_route
    res = _post(client, action="deny")
    assert res.status_code == 200 and res.json()["confirmed"] is True
    assert term.typed == [[("3", False)], [("\r", False)]]


def test_the_no_row_is_found_where_the_numbers_put_it(permission_route):
    client, term, _ = permission_route
    term.lines = NO_SESSION_ROW
    assert _post(client, action="deny").status_code == 200
    assert term.typed == [[("2", False)], [("\r", False)]]


def test_an_unconfirmed_answer_says_so(permission_route):
    client, term, _ = permission_route
    term.log_closes = False
    assert _post(client, action="allow").json() == {"ok": True, "action": "allow", "confirmed": False}


@pytest.mark.parametrize("body, status", [
    ({"action": "dance"}, 400),
    ({"action": "allow", "request_id": ""}, 400),
])
def test_a_malformed_request_types_nothing(permission_route, body, status):
    client, term, _ = permission_route
    res = client.post("/api/claude-code/sessions/s1/permission", json={"request_id": "r1", **body})
    assert res.status_code == status and term.typed == []


def test_nothing_is_typed_unless_this_exact_request_is_waiting_and_showing(permission_route):
    client, term, state = permission_route
    assert _post(client, action="allow", request_id="other").status_code == 409

    term.lines = PROMPT_SCREEN  # the dialog is not on the screen
    res = _post(client, action="allow")
    assert res.status_code == 409 and "doesn't show this request's options" in res.json()["detail"]

    term.lines = _with(SHELL, "Run the requested Python command", "Create file")  # another request's dialog
    assert _post(client, action="allow").status_code == 409

    term.lines = SHORT  # too short to show No: Deny is refused, Allow is not
    assert _post(client, action="deny").status_code == 409
    assert term.typed == []

    term.lines = SHELL
    state["session"] = {**state["session"], "kind": "remote"}
    assert _post(client, action="allow").status_code == 409
    state["session"] = None
    assert _post(client, action="allow").status_code == 409
    assert term.typed == []


def test_a_deny_whose_cursor_never_lands_presses_no_enter(permission_route, monkeypatch):
    from app.webapp.routers.sessions import session_permission as router
    client, term, _ = permission_route

    async def stuck(port, sid, keys):
        term.typed.append(keys)  # the screen never moves

    monkeypatch.setattr(router, "_type_into_pty", stuck)
    assert _post(client, action="deny").status_code == 502
    assert term.typed == [[("3", False)]]
