"""Copilot's ``ask_user``: the captured event shapes, the form on the screen, and
the ``/answer`` route against a fake of Copilot's form.

``copilot_ask_user.jsonl`` is what Copilot CLI 1.0.117 wrote for throwaway
questions (answered, declined, cancelled, an empty form, an autopilot decline).
The screens are the ones it painted. The long-list screens are 1.0.121's.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.session_view.reading import transcript as st
from src.session_view.screen import ask_form
from src.session_view.screen.capture_screen import screen_lines
from src.transcript_flavors import ask_user_question as ask
from src.vt_snapshot import VtSnapshot
from tests._pc_trust import treat_testclient_as_pc

CAPTURE = Path(__file__).resolve().parents[2] / "fixtures" / "copilot_ask_user.jsonl"


def _events() -> List[Dict[str, Any]]:
    return [json.loads(line) for line in CAPTURE.read_text(encoding="utf-8").splitlines()]


_NINE_LABELS = tuple(f"{i}. {text}" for i, text in enumerate((
    "Add regression tests for the parser so the quoting bug cannot come back unnoticed",
    "Update the readme with the new setup steps and the two environment variables",
    "Rename the storage module so its name says what it actually holds today",
    "Remove the dead code paths left behind after the migration to the new client",
    "Tighten the type hints on the public functions in the service layer",
    "Add logging around the retry loop so the next failure can be diagnosed",
    "Refresh the architecture diagram to include the new background worker",
    "Bump the pinned dependencies and re-run the whole test suite",
    "Write a short note describing the decision and why the other option lost"), 1))
# A list longer than a small terminal; the first and last defaults start ticked.
_NINE = {"type": "tool.execution_start", "data": {
    "toolCallId": "call_nine", "toolName": "ask_user", "arguments": {
        "message": "Several follow-ups are independent of one another.\n"
                   "Tell me which ones to do now; anything you leave out I will note for later.",
        "requestedSchema": {"properties": {"picks": {
            "type": "array", "title": "Follow-ups", "description": "Pick any number",
            "items": {"type": "string", "enum": list(_NINE_LABELS)},
            "default": [_NINE_LABELS[0], _NINE_LABELS[8]]}}}}}}


def _form(message: str) -> ask.AskForm:
    for e in [*_events(), _NINE]:
        args = e["data"].get("arguments")
        if args and args["message"] == message:
            return ask.form_from_arguments(args)
    raise AssertionError(message)


def _entries(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return st.copilot_entries([(i, json.dumps(e)) for i, e in enumerate(events)])


# --- the captured shapes -----------------------------------------------------


def test_every_captured_field_type_is_read():
    form = _form("Plan lunch")
    assert [(f.title, f.kind, f.labels, f.values) for f in form.fields] == [
        ("Dish", ask.SINGLE, ("Pizza", "Soup"), ("p", "s")),
        ("Sides", ask.MULTI, ("rice", "salad"), ("rice", "salad")),
        ("Spicy", ask.SINGLE, ("Yes", "No"), (True, False)),
        ("Notes", ask.TEXT, (), ()),
        ("People", ask.NUMBER, (), ()),
    ]
    card = ask.form_for_card(form)["fields"]
    assert [f["default"] for f in card] == [[2], [], [], "none", ""]
    assert _form("Pick a fruit").fields[0].labels == ("Red apple", "Yellow banana", "Dark cherry")
    assert ask.form_for_card(_form("Pick sides"))["fields"][0]["default"] == [2]


@pytest.mark.parametrize("props", [
    {},
    {"a": {"type": "object"}},
    {"a": {"type": ["number", "integer"]}},
    {"a": {"type": "string", "enum": []}},
    {"a": {"type": "string", "enum": ["x", " x "]}},
    {"a": {"type": "string", "enum": ["x"], "enumNames": ["X", "Y"]}},
    {"a": {"type": "array", "items": {"type": "number"}}},
    {"a": {"type": "string", "title": "Same"}, "b": {"type": "string", "title": "Same"}},
    {"a": {"type": "string"}, "b": {"type": "null"}},
])
def test_a_form_the_card_cannot_represent_has_no_fields(props):
    form = ask.form_from_arguments({"message": "Which?", "requestedSchema": {"properties": props}})
    assert form == ask.AskForm("Which?")
    with pytest.raises(ask.AnswerError, match="only be answered in the terminal"):
        ask.targets(form, [])


def test_entries_carry_the_form_the_outcome_and_the_answers():
    calls = [e for e in _entries(_events()) if e["kind"] == "tool_call"]
    assert [(e["ask"]["message"], e["call_id"], e["ask_outcome"]) for e in calls] == [
        ("Pick a fruit", "call_1", "answered"),
        ("Pick sides", "call_2", "answered"),
        ("Plan lunch", "call_3", "answered"),
        ("Proceed?", "call_4", "declined"),
        ("Proceed two?", "call_5", "cancelled"),
        ("Empty form", "call_6", "answered"),
        ("Autopilot fruit", "call_7", "declined"),
    ]
    assert calls[0]["ask_answers"] == [{"picked": [], "text": "kiwi 2"}]
    assert calls[1]["ask_answers"] == [{"picked": [1, 2], "text": "plain"}]
    assert calls[2]["ask_answers"] == [
        {"picked": [2], "text": ""}, None, {"picked": [1], "text": ""},
        {"picked": [], "text": "two words"}, {"picked": [], "text": "4"},
    ]
    assert all("ask_answers" not in calls[i] for i in (3, 4, 6))


def test_a_result_whose_call_is_on_an_earlier_page_still_says_how_it_ended():
    (result,) = _entries(_events()[1:3])
    assert result["kind"] == "tool_result" and result["tool_use_id"] == "call_1"
    assert result["ask_outcome"] == "answered"
    assert result["ask_answers"] == [{"picked": [], "text": "kiwi 2"}]


def test_a_sub_agents_question_stays_a_tool_row():
    event = _events()[0]
    event["data"]["parentToolCallId"] = "call_task"
    (entry,) = _entries([event])
    assert "ask" not in entry and "call_id" not in entry


# --- which call is waiting ---------------------------------------------------


def _tail(*events: Dict[str, Any]) -> str:
    return "\n".join(json.dumps(e) for e in events)


def test_only_an_unanswered_call_of_the_session_itself_is_pending():
    start, response, done = _events()[:3]
    assert ask.pending_ask("{torn\n" + _tail(start, response))["id"] == "call_1"
    assert ask.pending_ask(_tail(start, response, done)) is None
    assert ask.pending_ask(_tail(start, {"type": "user.message", "data": {"content": "go on"}})) is None
    assert ask.pending_ask(_tail(start, {"type": "abort", "data": {}})) is None
    start["data"]["parentToolCallId"] = "call_task"
    assert ask.pending_ask(_tail(start)) is None


def test_a_sub_agents_events_neither_close_nor_add_a_waiting_call():
    """A sub-agent's events carry a top-level ``agentId`` and, as logged on 1.0.129,
    no ``parentToolCallId`` on its prompt."""
    start = _events()[0]
    prompt = {"type": "user.message", "agentId": "agent-1", "data": {"content": "look around"}}
    own = {**_call("start", "theirs"), "agentId": "agent-1"}
    assert [c["id"] for c in ask.pending_asks(_tail(start, prompt, own))] == ["call_1"]


def _call(kind: str, call_id: str) -> Dict[str, Any]:
    return {"type": f"tool.execution_{kind}",
            "data": {"toolCallId": call_id, "toolName": "ask_user", "arguments": {}}}


def test_two_calls_in_one_turn_wait_oldest_first():
    """Copilot shows the first of two parallel calls, then the second once it is
    answered (probed on 1.0.129)."""
    asks = [_call("start", "first"), _call("start", "second")]
    assert [c["id"] for c in ask.pending_asks(_tail(*asks))] == ["first", "second"]
    assert ask.pending_ask(_tail(*asks))["id"] == "first"
    assert ask.pending_ask(_tail(*asks, _call("complete", "first")))["id"] == "second"


# --- checking an answer ------------------------------------------------------


@pytest.mark.parametrize("message, answers, why", [
    ("Pick a fruit", [], "expected 1"),
    ("Pick a fruit", ["x"], "not an object"),
    ("Pick a fruit", [{}], "pick one option"),
    ("Pick a fruit", [{"options": [1, 2]}], "pick one option"),
    ("Pick a fruit", [{"options": [1], "text": "x"}], "pick one option"),
    ("Pick a fruit", [{"options": [4]}], "out of range"),
    ("Pick a fruit", [{"options": [True]}], "out of range"),
    ("Pick a fruit", [{"text": " \x1b "}], "empty"),
    ("Pick a fruit", [{"text": "x" * 20_001}], "over 20000"),
    ("Pick sides", [{}], "at least one"),
    ("Pick sides", [{"options": [1, 1]}], "out of range"),
    ("Plan lunch", [{"options": [1]}, {"options": [1]}, {"options": [1]}, {}, {"text": "many"}], "a number"),
])
def test_a_malformed_answer_is_refused_before_a_key_is_built(message, answers, why):
    with pytest.raises(ask.AnswerError, match=why):
        ask.targets(_form(message), answers)


def test_a_typed_answer_keeps_line_breaks_and_drops_other_control_keys():
    (target,) = ask.targets(_form("Pick a fruit"), [{"text": "  two\r\nlines\twith\x1b[A\x15 tabs  "}])
    assert target.text == "two\nlines with[A tabs"


# --- reading the screen ------------------------------------------------------

_SINGLE = """\
 ○ Asking user Pick a fruit                                         17s ┃
────────────────────────────────────────────────────────────
 Copilot needs information.
 Pick a fruit
 Fruit:
 Which fruit
   Red apple
 ❯ Yellow banana
   Dark cherry
   Other (type your answer)
 ↑/↓ select · enter accept · ctrl+d decline · esc cancel
────────────────────────────────────────────────────────────"""

_MULTI_OTHER = """\
 Copilot needs information.
 Pick sides
 Sides:
   ✓ Fries, salted
   ✓ Rice
 ❯ • Other (type your answer below)
 ↑/↓ select · space toggle · enter accept · ctrl+d decline · esc cancel
────────────────────────────────────────────────────────────
────────────────────────────────────────────────────────────
❯ plain
────────────────────────────────────────────────────────────"""

_NARROW = """\
 Copilot needs information.
 Plan a long lunch for the whole team on the
 next Friday of the month
 [Main dish for everyone]  Side dishes  →
 Main dish for everyone:
 The dish that most people will be eating
 during lunch
 ❯ Pizza with a very long list of toppings,
 baked in the oven
   Soup
   Other (type your answer)
 ↑/↓ select · space toggle · enter
 accept · tab next ·
 ctrl+d decline · esc cancel
──────────────────────────────────────────────"""

_NOTES = """\
 Copilot needs information.
 Plan lunch
  Dish   Sides   Spicy  [Notes]  People
 Notes
 ──────────────────────────────────────────────
 ❯ two words that
   wrap
 ──────────────────────────────────────────────
 enter accept · tab next · shift+tab prev · ctrl+d decline · esc clear
────────────────────────────────────────────────"""


_MOVED_OFF_DEFAULT = """ Copilot needs information.
 Plan lunch

 [Dish]  Sides   Spicy   Notes   People

 Dish:
 ❯ Pizza
 ✓ Soup
   Other (type your answer)

 ↑/↓ select · enter accept · tab next · ctrl+d decline · esc cancel
────────────────────────────────────────────────"""


def _field_form(*fields: ask.AskField) -> ask.AskForm:
    return ask.AskForm("m", fields)


_LONG = _field_form(
    ask.AskField("d", "Main dish for everyone", "", ask.SINGLE,
                 ("Pizza with a very long list of toppings, baked in the oven", "Soup"), ("p", "s")),
    ask.AskField("s", "Side dishes", "", ask.MULTI, ("rice", "salad"), ("rice", "salad")),
)


def test_the_form_is_read_off_the_screen():
    read = lambda text, form, i=0: ask_form.read_form(text.splitlines(), form, i)  # noqa: E731
    assert read(_SINGLE, _form("Pick a fruit")) == ask_form.Screen(cursor=1)
    assert read(_MULTI_OTHER, _form("Pick sides")) == ask_form.Screen(
        cursor=2, ticked=frozenset({0, 1}), box="plain")
    assert read(_MOVED_OFF_DEFAULT, _form("Plan lunch")) == ask_form.Screen(cursor=0)
    assert read(_NARROW, _LONG) == ask_form.Screen(cursor=0)
    assert read(_NOTES, _form("Plan lunch"), 3) == ask_form.Screen(box="twowordsthatwrap")


@pytest.mark.parametrize("screen, form, index", [
    ("", "Pick a fruit", 0),
    (_SINGLE.replace("Copilot needs information.", ""), "Pick a fruit", 0),
    (_SINGLE.replace("   Dark cherry\n", ""), "Pick a fruit", 0),          # a gap in the list
    (_SINGLE.replace("Dark cherry", "Dark plum"), "Pick a fruit", 0),      # another list
    (_SINGLE.replace("   Red", " ❯ Red"), "Pick a fruit", 0),              # mid-repaint
    (_SINGLE, "Pick sides", 0),
    (_NOTES, "Plan lunch", 0),                                             # another tab
    (_SINGLE.split(" ↑/↓")[0], "Pick a fruit", 0),                         # no hint line
])
def test_a_screen_that_does_not_plainly_show_the_field_is_none(screen, form, index):
    assert ask_form.read_form(screen.splitlines(), _form(form), index) is None


# Copilot scrolls a list that does not fit, with no mark saying so.
_FIRST_PAGE = """\
 Copilot needs information.
 Several follow-ups are independent of one another.
 Tell me which ones to do now; anything you leave out I will note for later.

 Follow-ups:
 Pick any number
 ❯ ✓ 1. Add regression tests for the parser so the quoting bug cannot come back
 unnoticed
   • 2. Update the readme with the new setup steps and the two environment
 variables
   • 3. Rename the storage module so its name says what it actually holds today
   • 4. Remove the dead code paths left behind after

 ↑/↓ select · space toggle · enter accept · ctrl+d decline · esc cancel
────────────────"""

# Scrolled to the end, after a question so long that its heading left the screen.
_LAST_PAGE_NO_HEADING = """\
 [Current]  Sessions   Issues   Pull requests   Gists

 Tell me which ones to do now; anything you leave out I will note for later.

 Follow-ups:
 Pick any number
 variables
   • 7. Refresh the architecture diagram to include the new background worker
   • 8. Bump the pinned dependencies and re-run the whole test suite
   ✓ 9. Write a short note describing the decision and why the other option
 lost
 ❯ • Other (type your answer below)

 ↑/↓ select · space toggle · enter accept · ctrl+d decline · esc cancel
────────────────
────────────────
❯ Type your answer...
────────────────"""


def test_a_scrolled_list_is_read_with_the_rows_it_hides():
    form = _form(_NINE["data"]["arguments"]["message"])
    read = lambda text: ask_form.read_form(text.splitlines(), form, 0)  # noqa: E731
    assert read(_FIRST_PAGE) == ask_form.Screen(
        cursor=0, ticked=frozenset({0}), unseen=frozenset(range(4, 10)))
    assert read(_LAST_PAGE_NO_HEADING) == ask_form.Screen(
        cursor=9, ticked=frozenset({8}), box="", unseen=frozenset(range(6)))
    # Neither the heading nor the question's own end: not this question.
    assert read(_LAST_PAGE_NO_HEADING.replace("note for later", "do next week")) is None


# --- the route, against a fake of Copilot's form -----------------------------


def _box_rows(text: str) -> List[str]:
    """The box shows the end of its text: four rows."""
    rows = [line[-120:] for line in text.split("\n")][-4:]
    return [f" ❯ {rows[0]}", *(f"   {row}" for row in rows[1:])]


class _Terminal:
    """Copilot's form as probed: keys in, screen out. ``accepted`` is what it
    would hand the agent, by field key, once the last Enter lands."""

    def __init__(self, form: ask.AskForm) -> None:
        self.form = form
        self.at = 0
        self.accepted: Any = None
        self.writes: List[str] = []
        self.keys_dropped = False
        self.enters_dropped = 0  # Enters the form takes no notice of
        self.window = 0  # list rows that fit; 0 = all of them
        self.rows = 0  # screen rows, the bottom ones kept; 0 = all of them
        self.cursor, self.ticked, self.box = [], [], []
        for f in form.fields:
            picks = [f.values.index(v) for v in f.values
                     if v == f.default or (isinstance(f.default, list) and v in f.default)]
            self.cursor.append(picks[0] if picks and f.kind == ask.SINGLE else 0)
            self.ticked.append(set(picks) if f.kind == ask.MULTI else set())
            self.box.append(str(f.default or "") if not f.labels else "")

    def lines(self) -> List[str]:
        if self.accepted is not None:
            return ["❯ "]
        f, rule = self.form.fields[self.at], "─" * 60
        out = ["some output", " Copilot needs information.", f" {self.form.message}"]
        if len(self.form.fields) > 1:
            out.append("".join(f"[{x.title}]" if x is f else f" {x.title} " for x in self.form.fields))
        if not f.labels:
            return out + [f" {f.title}", f" {rule}", *_box_rows(self.box[self.at]), f" {rule}",
                          " enter accept · ctrl+d decline · esc cancel", rule]
        out.append(f" {f.title}:")
        every = (*f.labels, "Other (type your answer)")
        # The first page, then whatever ends on the cursor's row.
        first = max(0, self.cursor[self.at] - self.window + 1) if self.window else 0
        for i, label in list(enumerate(every))[first:first + (self.window or len(every))]:
            tick = ("✓ " if i in self.ticked[self.at] else "• ") if f.kind == ask.MULTI else ""
            default = f.kind == ask.SINGLE and i < len(f.values) and f.values[i] == f.default
            mark = "❯" if i == self.cursor[self.at] else "✓" if default else " "
            out.append(f" {mark} {tick}{label}")
        out += [" ↑/↓ select · enter accept · ctrl+d decline · esc cancel", rule]
        if self.cursor[self.at] == len(f.labels):
            out += [rule, *_box_rows(self.box[self.at] or "Type your answer..."), rule]
        return out[-self.rows:] if self.rows else out

    def type(self, data: str) -> None:
        self.writes.append(data)
        if self.keys_dropped or self.accepted is not None:
            return
        for key in data:
            self._key(key)

    def _key(self, key: str) -> None:
        f, i = self.form.fields[self.at], self.at
        on_box = not f.labels or self.cursor[i] == len(f.labels)
        if key == "\r" and self.enters_dropped:
            self.enters_dropped -= 1
        elif key == "\r":
            self._enter(f, i)
        elif key == "\x0e":
            self.cursor[i] = min(len(f.labels), self.cursor[i] + 1)
        elif key == "\x10":
            self.cursor[i] = max(0, self.cursor[i] - 1)
        elif key == "\x15":
            self.box[i] = self.box[i][:self.box[i].rfind("\n") + 1]
        elif key == "\x7f":
            if on_box:
                self.box[i] = self.box[i][:-1]
        elif on_box:
            self.box[i] += key
        elif key == " " and f.kind == ask.MULTI:
            self.ticked[i] ^= {self.cursor[i]}

    def _enter(self, f: ask.AskField, i: int) -> None:
        if i + 1 < len(self.form.fields):
            self.at += 1
            return
        self.accepted = {}
        for n, g in enumerate(self.form.fields):
            if g.kind == ask.MULTI:
                values = [g.values[r] for r in sorted(self.ticked[n])]
                self.accepted[g.key] = values + ([self.box[n]] if self.box[n] else [])
            elif not g.labels or self.cursor[n] == len(g.labels):
                self.accepted[g.key] = self.box[n]
            else:
                self.accepted[g.key] = g.values[self.cursor[n]]


@pytest.fixture
def answer(webapp_client, monkeypatch, tmp_path):
    """``answer(message, answers)`` posts to the route with that captured
    question waiting; ``.terminal`` is the fake it types into."""
    from app.webapp.routers.sessions import session_answer as router
    from src.clients import session as session_client

    treat_testclient_as_pc(monkeypatch)
    monkeypatch.setattr(router, "_POLL_S", 0.001)
    monkeypatch.setattr(router, "_SETTLE_S", 0.2)
    client = webapp_client[0]
    log = tmp_path / "events.jsonl"

    class Harness:
        kind = "pty"
        rows = 40
        reason = None
        terminal: Any = None
        shown: Any = None
        closes = False  # the log records the answer once the form takes it
        shrinks_to = 0  # rows another viewer sets after the first write
        behind = False  # a second call of the same turn waits after this one

        def __call__(self, message: str, answers: Any, call_id: Any = None, settled: bool = False):
            events = [e for e in [*_events(), _NINE] if e["type"] == "tool.execution_start"
                      and e["data"]["arguments"]["message"] == message]
            if self.behind:
                events.append({**events[0], "data": {**events[0]["data"], "toolCallId": "call_behind"}})
            log.write_text(_tail(*events, *([] if not settled else [
                {"type": "tool.execution_complete", "data": {"toolCallId": events[0]["data"]["toolCallId"]}},
            ])), encoding="utf-8")
            self.terminal = self.terminal or _Terminal(_form(message))
            return client.post("/api/claude-code/sessions/s1/answer", json={
                "tool_use_id": call_id or events[0]["data"]["toolCallId"], "answers": answers})

    h = Harness()

    async def source(sid, cfg):
        if h.reason:
            return h.reason, None, None, "", "", None
        return None, "copilot", log, "copilot", "", {
            "session_id": sid, "kind": h.kind, "rows": h.rows, "cols": 53}

    def resize(port, sid, rows, cols):
        h.rows = h.terminal.rows = rows
        return {"ok": True}

    async def screen(cfg, session):
        return h.shown if h.shown is not None else h.terminal.lines()

    async def type_(port, sid, keys):
        for text, _enter in keys:
            h.terminal.type(text)
        if h.shrinks_to and len(h.terminal.writes) == 1:
            h.rows = h.terminal.rows = h.shrinks_to
        if h.closes and h.terminal.accepted is not None:
            call = json.loads(log.read_text(encoding="utf-8").splitlines()[0])["data"]["toolCallId"]
            log.write_text(_tail(*(json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()), {
                "type": "tool.execution_complete", "data": {"toolCallId": call}}), encoding="utf-8")

    monkeypatch.setattr(router, "resolve_source", source)
    monkeypatch.setattr(router, "_copilot_screen", screen)
    monkeypatch.setattr(router, "_type_into_pty", type_)
    monkeypatch.setattr(session_client, "resize", resize, raising=False)
    monkeypatch.setattr(session_client, "get_session",
                        lambda port, sid: {"rows": h.rows, "cols": 53})
    return h


def test_of_two_waiting_calls_only_the_one_on_screen_takes_keys(answer):
    """A later call is refused in words that keep its card open."""
    answer.behind = True
    res = answer("Pick a fruit", [{"options": [1]}], call_id="call_behind")
    assert res.status_code == 409 and "another question first" in res.json()["detail"]
    assert answer.terminal.writes == []
    assert answer("Pick a fruit", [{"options": [1]}]).status_code == 200


def test_the_answer_route_is_passkey_gated():
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/claude-code/sessions/abc/answer") == "passkey"


@pytest.mark.parametrize("message, answers, accepted", [
    ("Pick a fruit", [{"options": [3]}], {"fruit": "cherry"}),
    ("Pick a fruit", [{"options": [1]}], {"fruit": "apple"}),
    ("Pick a fruit", [{"text": "kiwi 2"}], {"fruit": "kiwi 2"}),
    ("Pick sides", [{"options": [1]}], {"s": ["f"]}),                      # the default is unticked
    ("Pick sides", [{"options": [2, 1], "text": "plain"}], {"s": ["f", "r", "plain"]}),
    ("Pick sides", [{"text": "red onion, thin"}], {"s": ["red onion, thin"]}),
    ("Plan lunch",
     [{"options": [1]}, {"options": [2]}, {"options": [2]}, {"text": ""}, {"text": "4"}],
     {"dish": "p", "sides": ["salad"], "spicy": False, "notes": "", "n": "4"}),
    ("Plan lunch",
     [{"text": "pie"}, {"options": [1]}, {"options": [1]}, {"text": "word " * 90}, {"text": ""}],
     {"dish": "pie", "sides": ["rice"], "spicy": True, "notes": ("word " * 90).strip(), "n": ""}),
])
def test_an_answer_reaches_the_form(answer, message, answers, accepted):
    res = answer(message, answers)
    assert res.status_code == 200, res.text
    assert res.json()["delivered"] == "unconfirmed"
    assert answer.terminal.accepted == accepted


@pytest.mark.parametrize("window", [1, 4])
@pytest.mark.parametrize("answers, picked", [
    ([{"text": "all of them"}], ["all of them"]),
    ([{"options": [5]}], [_NINE_LABELS[4]]),
    ([{"options": [2, 7, 9]}], [_NINE_LABELS[1], _NINE_LABELS[6], _NINE_LABELS[8]]),
])
def test_an_answer_reaches_a_list_longer_than_the_terminal(answer, window, answers, picked):
    message = _NINE["data"]["arguments"]["message"]
    answer.terminal = _Terminal(_form(message))
    answer.terminal.window = window
    res = answer(message, answers)
    assert res.status_code == 200, res.text
    assert answer.terminal.accepted == {"picks": picked}


@pytest.mark.parametrize("answers, picked", [
    ([{"options": [2, 5, 9], "text": "and the herbs"}],
     [_NINE_LABELS[1], _NINE_LABELS[4], _NINE_LABELS[8], "and the herbs"]),
    ([{"text": "none of these"}], ["none of these"]),
])
def test_a_phone_too_short_for_the_form_is_answered_and_keeps_its_size(answer, answers, picked):
    """At 12 rows the Other box pushes the list off the screen: the terminal
    is grown for the answer and given its 12 rows back afterwards."""
    message = _NINE["data"]["arguments"]["message"]
    answer.terminal = _Terminal(_form(message))
    answer.rows = answer.terminal.rows = 12
    res = answer(message, answers)
    assert res.status_code == 200, res.text
    assert answer.terminal.accepted == {"picks": picked}
    assert answer.rows == 12


def test_what_the_terminal_already_holds_is_put_right_first(answer):
    """Ticks, a moved cursor and text left in the Other box, out of sight,
    would all ride along with a blind answer."""
    answer.terminal = t = _Terminal(_form("Pick sides"))
    t.cursor[0], t.ticked[0], t.box[0] = 1, {0}, "left over"
    assert answer("Pick sides", [{"options": [2]}]).status_code == 200
    assert t.accepted == {"s": ["r"]}


def test_a_question_no_longer_waiting_types_nothing(answer):
    for res in (answer("Pick a fruit", [{"options": [1]}], call_id="call_other"),
                answer("Pick a fruit", [{"options": [1]}], settled=True)):
        assert res.status_code == 409 and "no longer waiting" in res.json()["detail"]
    assert answer.terminal.writes == []


def test_an_ended_or_unreachable_session_and_a_bad_answer_are_refused(answer):
    assert answer("Pick a fruit", [{"options": [9]}]).status_code == 400
    assert answer("Empty form", []).status_code == 400
    answer.reason = "session_not_found"
    assert answer("Pick a fruit", [{"options": [1]}]).status_code == 409
    answer.reason = "session_host_unreachable"
    assert answer("Pick a fruit", [{"options": [1]}]).status_code == 503
    assert answer.terminal.writes == []


def test_a_detached_session_is_sent_to_the_pc_console(answer):
    answer.kind = "remote"
    res = answer("Pick a fruit", [{"options": [1]}])
    assert res.status_code == 409 and "PC console" in res.json()["detail"]
    assert answer.terminal.writes == []


def test_a_screen_without_the_form_types_nothing(answer):
    answer.shown = ["❯ ", "Interactive"]
    res = answer("Pick a fruit", [{"options": [1]}])
    assert res.status_code == 409 and "answer it in the terminal" in res.json()["detail"]
    assert answer.terminal.writes == []


def test_enter_never_follows_a_write_the_screen_did_not_show(answer):
    answer.terminal = _Terminal(_form("Pick a fruit"))
    answer.terminal.keys_dropped = True
    res = answer("Pick a fruit", [{"options": [2]}])
    assert res.status_code == 502 and "Enter was not pressed" in res.json()["detail"]
    assert answer.terminal.writes == [ask_form.CURSOR_DOWN]


@pytest.mark.parametrize("dropped, status", [(0, 200), (1, 200), (2, 502)])
def test_an_enter_the_form_ignores_is_pressed_once_more(answer, dropped, status):
    answer.terminal = _Terminal(_form("Pick a fruit"))
    answer.terminal.enters_dropped, answer.closes = dropped, True
    res = answer("Pick a fruit", [{"options": [3]}])
    assert res.status_code == status, res.text
    enters = [w for w in answer.terminal.writes if w == ask_form.ENTER]
    assert len(enters) == min(dropped + 1, 2)
    if status == 200:
        assert res.json()["delivered"] == "confirmed"
        assert answer.terminal.accepted == {"fruit": "cherry"}
    else:
        assert "did not accept Enter" in res.json()["detail"]


def test_a_terminal_shrunk_mid_answer_is_given_room_again(answer):
    """The Terminal view or another device takes the PTY's size back while
    the answer is typed (#1185): without the field's title nothing reads."""
    answer.terminal = _Terminal(_form("Pick a fruit"))
    answer.shrinks_to = 5
    res = answer("Pick a fruit", [{"options": [3]}])
    assert res.status_code == 200, res.text
    assert answer.terminal.accepted == {"fruit": "cherry"}
    assert answer.rows == 5


# Copilot 1.0.125 on 12x45 with the cursor on the last of three wrapped options:
# one list row, holding only that option's first line.
_CUT_CURSOR_ROW = [
    " and the review found nothing that blocks",
    " it. How should this lane finish the work",
    " from here?",
    "",
    " Next step:",
    " ❯ Close the pull request without merging",
    "",
    " ↑/↓ select · enter accept · ctrl+d decline",
    " · esc cancel",
]


@pytest.mark.parametrize("other, cursor", [
    ("Keep the branch open and wait for another review round", 2),
    ("Close the pull request without merging it", None),  # two options it could be
])
def test_a_cursor_row_cut_to_its_first_line_is_read_when_it_can_only_be_one(other, cursor):
    form = ask.form_from_arguments({
        "message": "The review found nothing that blocks it. How should this lane finish the work from here?",
        "requestedSchema": {"properties": {"next": {"type": "string", "title": "Next step", "enum": [
            "Merge the pull request now and restart", other,
            "Close the pull request without merging and file a follow-up issue",
        ]}}},
    })
    screen = ask_form.read_form(_CUT_CURSOR_ROW, form, 0)
    assert (screen.cursor if screen else None) == cursor


def test_an_option_label_with_an_emoji_is_read_off_the_screen():
    """The route's own path: the session-host's mirror renders its frame, the
    frame is rendered again, and the form is read from those lines."""
    label = "⚠️ Wait for review"
    form = _field_form(ask.AskField(
        "n", "Next step", "", ask.SINGLE, (label, "Ship now"), ("wait", "ship")))
    vt = VtSnapshot(12, 80)
    vt.feed("\r\n".join((
        " Copilot needs information.",
        " What next?",
        "",
        " Next step:",
        f" ❯ {label}",
        "   Ship now",
        "   Other (type your answer)",
        "",
        " ↑/↓ select · enter accept · esc cancel",
    )))
    lines = screen_lines(vt.render(), 12, 80)
    assert ask_form.read_form(lines, form, 0) == ask_form.Screen(cursor=0)


def test_two_answers_at_once_are_refused(answer):
    from app.webapp.routers.sessions import session_answer as router

    router._answering.add("s1")
    try:
        res = answer("Pick a fruit", [{"options": [1]}])
    finally:
        router._answering.discard("s1")
    assert res.status_code == 409 and "already being answered" in res.json()["detail"]
    assert answer.terminal.writes == []


def test_a_socket_that_fails_first_says_nothing_was_sent(answer, monkeypatch):
    from app.webapp.routers.sessions import session_answer as router

    async def broken(port, sid, keys):
        raise router._PartialAnswer(0, 1, "terminal socket failed")

    monkeypatch.setattr(router, "_type_into_pty", broken)
    res = answer("Pick a fruit", [{"options": [2]}])
    assert res.status_code == 502 and "nothing reached" in res.json()["detail"]


def test_the_field_limit_is_the_answer_routes_limit() -> None:
    """The fields name the route's ceiling, so what a field takes can be sent."""
    import re
    board = Path(__file__).resolve().parents[3] / "app" / "webapp" / "static" / "board"
    for name, const in (("answer-item.js", "ANSWER_TEXT_MAX"), ("lane-prompts/plan-review.js", "NOTE_MAX")):
        found = re.search(rf"const {const} = (\d+);", (board / name).read_text(encoding="utf-8"))
        assert found and int(found.group(1)) == ask.FREE_TEXT_MAX, name


@pytest.mark.parametrize("message, answers, key", [
    ("Pick a fruit", [{"text": "a line of an answer\n" * 150 + "a\nb\nc\nd\nEND"}], "fruit"),
    ("Pick a fruit", [{"text": ("a line of an answer\n" * 1_200)[:19_997] + "END"}], "fruit"),
    ("Pick sides", [{"options": [1], "text": "a line of an answer\n" * 150 + "END"}], "s"),
])
def test_a_long_answer_of_several_lines_reaches_the_form(answer, message, answers, key):
    """Through the route: only the box's last rows are on screen, and short ones at that."""
    res = answer(message, answers)
    assert res.status_code == 200, res.text
    got = answer.terminal.accepted[key]
    assert (got[-1] if isinstance(got, list) else got) == answers[0]["text"]


def test_stale_lines_in_the_box_never_go_ahead_of_the_answer(answer):
    """One Ctrl+U empties only the cursor's line, and the screen check reads only
    the box's end, so the box is emptied before the answer is typed."""
    text = "one\ntwo\nthree\nfour\nthe real answer, long enough to be told by its visible end"
    terminal = answer.terminal = _Terminal(_form("Pick a fruit"))
    terminal.cursor[0] = len(terminal.form.fields[0].labels)
    terminal.box[0] = "stale one\nstale two\nstale three"
    assert answer("Pick a fruit", [{"text": text}]).status_code == 200
    assert terminal.accepted["fruit"] == text
