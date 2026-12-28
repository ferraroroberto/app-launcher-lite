"""Chat question card checks: Copilot's ask_user as a card, answered from Chat, and how each ending reads.

Run from a test that already has the chat open on the fake clock."""

from __future__ import annotations

import functools
import json as _json
import re

from playwright.sync_api import Locator, Page, expect

from tests.e2e._surface import surface
from tests.e2e.chat._support import _SID, _tick, _tool, _Transcript, _turn
from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS


def _field(title: str, kind: str, options: list[str], default) -> dict:
    return {"title": title, "description": "", "kind": kind, "options": options, "default": default}


_FRUIT = [_field("Fruit", "single", ["Red apple", "Yellow banana"], [])]
_LUNCH = [
    _field("Dish", "single", ["Pizza", "Soup"], [2]),
    _field("Sides", "multi", ["Fries, salted", "Rice"], []),
    _field("People", "number", [], "3"),
]


def _ask(call_id: str, offset: int, fields: list[dict], **ended) -> dict:
    return {
        "kind": "tool_call", "timestamp": "2026-11-30T10:01:02Z", "name": "ask_user",
        "summary": "Pick one", "call_id": call_id, "ask": {"message": "Pick one", "fields": fields},
        "result": "User responded" if ended else None, "result_truncated": False,
        "sidechain": False, "offset": offset, **ended,
    }


def _card(page: Page, call_id: str) -> Locator:
    return page.locator(f'#transcriptList .tr-ask-item[data-call-id="{call_id}"]')


def _pick_one_and_overfill(section: Locator, submit: Locator) -> None:
    """Tick the first option; past the route's ceiling the field says so rather than stopping silently."""
    section.locator(".tr-ask-opt").first.click()
    section.locator(".tr-ask-input").fill("x" * 20001)
    expect(section.locator(".tr-ask-count")).to_contain_text("1 characters over the 20000 limit")
    expect(submit).to_be_disabled()


def check_a_question_is_answered_from_its_card(page: Page, tr: _Transcript) -> None:
    posts: list[dict] = []
    failing: list[tuple[int, str]] = []

    def _answer(route) -> None:
        posts.append(route.request.post_data_json)
        status, detail = failing.pop() if failing else (200, "")
        body = {"detail": detail} if detail else {"ok": True, "delivered": "unconfirmed", "steps": 2}
        route.fulfill(status=status, content_type="application/json", body=_json.dumps(body))

    page.route(re.compile(r".*/api/claude-code/sessions/" + _SID + r"/answer$"), _answer)
    tr.append(
        _ask("call_typed", 400, _FRUIT, ask_outcome="answered",
             ask_answers=[{"picked": [], "text": "kiwi"}]),
        _ask("call_declined", 410, _FRUIT, ask_outcome="declined"),
        _ask("call_empty", 420, []),
        _turn("assistant", "moving on", 430),
        _ask("call_live", 500, _FRUIT),
    )
    _tick(page, tr)

    card = functools.partial(_card, page)

    # Endings are history: what was typed, or that there was no answer.
    live = card("call_live")
    expect(live.locator(".tr-ask-opt:enabled")).to_have_count(2, timeout=OVERLAY_OPEN_MS)
    surface(page, "chat.question-card")
    expect(card("call_typed").locator(".tr-ask-typed")).to_have_text("Typed answer: “kiwi”")
    expect(card("call_declined").locator(".tr-ask-status")).to_contain_text("Declined")
    expect(page.locator("#transcriptList .tr-ask-opt:enabled")).to_have_count(2)
    # No dictation: the mic is greyed, and typing still answers.
    expect(live.locator(".tr-ask-mic")).to_be_disabled()
    expect(live.locator(".tr-ask-mic")).to_be_visible()
    send = live.locator(".tr-ask-send")
    expect(send).to_be_disabled()
    # The text field keeps its width beside Send.
    boxes = [live.locator(sel).bounding_box() for sel in (".tr-ask-input", ".tr-ask-send")]
    assert boxes[0]["width"] > boxes[1]["width"]

    # A refusal with nothing typed leaves the card live to try again.
    failing.append((409, "The terminal doesn't show this question"))
    live.locator(".tr-ask-opt").nth(1).click()
    expect(live.locator(".tr-ask-opt:enabled")).to_have_count(2)
    # One tap answers a lone single choice, and the card locks until it lands.
    live.locator(".tr-ask-opt").nth(1).click()
    expect(live.locator(".tr-ask-status")).to_contain_text("Answer sent")
    expect(live.locator(".tr-ask-opt:enabled")).to_have_count(0)
    assert posts == [{"tool_use_id": "call_live", "answers": [{"options": [2]}]}] * 2
    tr.entries[-1] = _ask("call_live", 500, _FRUIT, ask_outcome="answered",
                          ask_answers=[{"picked": [2], "text": ""}])
    tr.append(_ask("call_lunch", 600, _LUNCH))
    _tick(page, tr)
    expect(card("call_live").locator('.tr-ask-opt[aria-pressed="true"] .tr-ask-label')).to_have_text("Yellow banana")

    # Several fields: defaults start picked, Submit waits for every choice.
    lunch = card("call_lunch")
    submit = lunch.locator(".tr-ask-submit")
    expect(lunch.locator('.tr-ask-opt[aria-pressed="true"] .tr-ask-label')).to_have_text("Soup")
    expect(submit).to_be_disabled()
    sides = lunch.locator('.tr-ask-q[data-q="1"]')
    _pick_one_and_overfill(sides, submit)
    sides.locator(".tr-ask-input").fill("slaw")
    # A file goes into the answer as its path; a number box takes none.
    page.route(re.compile(r".*/api/claude-code/sessions/" + _SID + r"/image\?inline=1$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps({"path": "/tmp/demo/menu.txt"})))
    expect(lunch.locator(".tr-ask-attach")).to_have_count(2)
    sides.locator('input[type="file"]').set_input_files(
        {"name": "menu.txt", "mimeType": "text/plain", "buffer": b"menu"})
    expect(sides.locator(".tr-ask-input")).to_have_value("slaw /tmp/demo/menu.txt")
    people = lunch.locator('.tr-ask-q[data-q="2"] .tr-ask-input')
    expect(people).to_have_value("3")
    people.fill("many")
    expect(submit).to_be_disabled()
    people.fill("")
    failing.append((502, "Answer only partly sent: check the terminal"))
    submit.click()
    # Half sent: no retry is offered, and the card says where to look.
    expect(lunch.locator(".tr-ask-status")).to_have_text("Answer only partly sent: check the terminal")
    expect(submit).to_be_hidden()
    assert posts[-1]["answers"] == [{"options": [2]}, {"options": [1], "text": "slaw /tmp/demo/menu.txt"}, {"text": ""}]

    # A form the card cannot represent says where to answer it.
    tr.entries[-1] = _ask("call_lunch", 600, _LUNCH, ask_outcome="cancelled")
    tr.append(_ask("call_odd", 700, []))
    _tick(page, tr)
    expect(lunch.locator(".tr-ask-status")).to_contain_text("Cancelled")
    expect(card("call_odd").locator(".tr-ask-status")).to_contain_text("answer it in the terminal")
    expect(card("call_odd").locator("button")).to_have_count(0)
    _check_two_waiting_calls_answer_in_order(page, tr, posts, failing)


def _check_two_waiting_calls_answer_in_order(
    page: Page, tr: _Transcript, posts: list[dict], failing: list[tuple[int, str]],
) -> None:
    """Two question calls in one turn: the first takes the answer, the second opens by itself."""
    # A tool call the agent made beside them closes neither.
    tr.append(_turn("assistant", "two more", 790), _ask("call_first", 800, _FRUIT), _ask("call_second", 810, _FRUIT),
              _tool("Read", "conftest.py", "ok", 820))
    _tick(page, tr)
    first, second = _card(page, "call_first"), _card(page, "call_second")
    expect(first).to_have_attribute("data-mode", "live", timeout=OVERLAY_OPEN_MS)
    expect(second.locator(".tr-ask-status")).to_have_text("Next: answer the question above first")
    expect(second.locator(".tr-ask-opt:enabled")).to_have_count(0)
    # The server's "not yet" leaves the card open, unlike "no longer waiting".
    failing.append((409, "The terminal is showing another question first: answer that one, then this"))
    first.locator(".tr-ask-opt").first.click()
    expect(first).to_have_attribute("data-mode", "live")
    first.locator(".tr-ask-opt").first.click()
    expect(first).to_have_attribute("data-mode", "sent")
    # Sent is not taken: the terminal shows the first until its result.
    expect(second).to_have_attribute("data-mode", "next")
    tr.append(_answered("call_first", 830))
    _tick(page, tr)
    expect(first).to_have_attribute("data-mode", "answered", timeout=OVERLAY_OPEN_MS)
    expect(second).to_have_attribute("data-mode", "live")
    second.locator(".tr-ask-opt").first.click()
    expect(second).to_have_attribute("data-mode", "sent")
    assert [p["tool_use_id"] for p in posts[-2:]] == ["call_first", "call_second"], posts


def _answered(call_id: str, offset: int) -> dict:
    """The end of a waiting :func:`_ask`, as a result line of its own."""
    return {
        "kind": "tool_result", "timestamp": "2026-11-30T10:01:09Z", "text": "User responded",
        "truncated": False, "tool_use_id": call_id, "ask_outcome": "answered",
        "ask_answers": [{"picked": [1], "text": ""}], "sidechain": False, "offset": offset,
    }
