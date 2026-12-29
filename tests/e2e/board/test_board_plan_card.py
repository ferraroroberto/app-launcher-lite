"""Board e2e: a lane stopped on its plan shows it as a card with Approve, Refine and Open session,
and the permission prompt it asks next as a card with Allow, Deny and Open session.

Hermetic: the board and the plan-review route are mocked. The server half (the log
and screen readers, the route's refusals, what is typed) is covered by
tests/unit/sessions/test_plan_review.py against screens Copilot CLI 1.0.128 painted.
"""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._contrast import contrast_ratio
from tests.e2e._surface import surface
from tests.e2e.board import _permission_card
from tests.e2e.board._support import (
    _board_payload,
    _mock_board,
    _open_board,
    _route_board_from,
)
from tests.e2e.fixtures.waits import flush_requests, stable_eval, wait_until

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

SID = "s-plan"
PLAN = "- Check hello.txt does not already exist\n- Create hello.txt containing hi\n- Verify the file"
ROW = '.board-list[data-col="your_turn"] li.board-item-session'
BLOCK = ROW + " .board-plan:not(.board-permission)"


def _payload() -> dict:
    payload = _board_payload()
    card = payload["columns"]["your_turn"][0]
    card.update(session_id=SID, status="awaiting-decision")
    card["summary"] = {
        "ref": "repo-a#9", "tone": "stopped", "mr": None, "line": "Plan ready for your review",
        "needs": "Check hello.txt does not already exist", "plan": {"id": "call-1", "summary": PLAN},
    }
    return payload


def _one_line(button) -> bool:
    return bool(stable_eval(button, """el => {
      const r = document.createRange(); r.selectNodeContents(el);
      return r.getClientRects().length === 1;
    }"""))


def test_a_waiting_plan_is_a_card_that_can_be_refined_then_approved(authed_page: Page, base_url: str) -> None:
    """The plan sits under its row with three actions, readable in both themes. Refine
    opens a sheet that posts the note (an empty one posts nothing); Approve posts the
    call the block shows, and once the server's board no longer carries the plan the
    block is gone."""
    page = authed_page
    posts: list = []
    served = {"body": _payload()}

    def _review(route) -> None:
        posts.append(_json.loads(route.request.post_data or "{}"))
        if posts[-1]["action"] == "approve":  # the log shows the plan answered, and the lane asks next
            _permission_card.ask(served, "req-1")
        route.fulfill(status=200, content_type="application/json",
                      body=_json.dumps({"ok": True, "action": posts[-1]["action"], "confirmed": True}))

    page.route(re.compile(rf".*/api/claude-code/sessions/{SID}/plan-review$"), _review)
    asked = _permission_card.route_answers(page, served, SID)
    _mock_board(page, served["body"])
    _route_board_from(page, served)
    _open_board(page, base_url)

    block = page.locator(BLOCK)
    expect(block).to_have_count(1)
    expect(block.locator(".board-plan-head")).to_have_text("Plan ready for review")
    expect(block.locator(".board-plan-text")).to_contain_text("Create hello.txt containing hi")
    buttons = block.locator(".board-plan-btn")
    expect(buttons).to_have_text(["Approve", "Refine", "Open session"])
    expect(block.locator('[data-row-action="decision"]')).to_have_text(["Approve", "Refine"])
    assert _one_line(block.locator(".board-plan-open")), "Open session wrapped onto two lines"

    root = page.locator("html")
    theme = root.get_attribute("data-theme")
    for shown in ("light", "dark"):
        root.evaluate("(el, t) => el.setAttribute('data-theme', t)", shown)
        for i in range(3):
            ratio = contrast_ratio(buttons.nth(i))
            assert ratio >= 4.5, f"{shown}: {buttons.nth(i).inner_text()} reads {ratio:.2f}:1"
        assert contrast_ratio(block.locator(".board-plan-head")) >= 4.5, shown
    root.evaluate("(el, t) => el.setAttribute('data-theme', t)", theme)

    buttons.nth(1).click()
    dialog = page.locator("#planReviewDialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#planReviewPlan")).to_contain_text("Verify the file")
    surface(page, "board.plan-refine-sheet")
    dialog.locator("#planReviewSend").click()
    flush_requests(page)
    assert posts == [], "an empty note must post nothing"
    note = dialog.locator("#planReviewNote")
    expect(note.locator(".composer-mic")).to_be_visible()
    expect(note.locator(".composer-image")).to_be_visible()
    # A long note of several lines goes whole.
    long_note = "keep it smaller\n" * 100 + "and quicker"
    note.locator(".composer-input").fill(long_note)
    # A closed sheet keeps the note while the same plan waits.
    dialog.locator("#planReviewClose").click()
    expect(dialog).to_be_hidden()
    buttons.nth(1).click()
    expect(note.locator(".composer-input")).to_have_value(long_note)
    dialog.locator("#planReviewSend").click()
    wait_until(page, lambda: len(posts) == 1, "the refine POST")
    assert posts == [{"call_id": "call-1", "action": "refine", "note": long_note}]
    expect(dialog).to_be_hidden()
    expect(page.locator(".toast")).to_contain_text("revising its plan")
    expect(block).to_have_count(1)  # the plan still waits: the lane is revising it

    buttons.nth(0).click()
    wait_until(page, lambda: len(posts) == 2, "the approve POST")
    assert posts[1] == {"call_id": "call-1", "action": "approve"}
    expect(page.locator(".toast")).to_contain_text("Plan approved")
    expect(block).to_have_count(0)
    expect(page.locator(ROW)).to_have_count(1)
    _permission_card.check_block(page, ROW, asked)
