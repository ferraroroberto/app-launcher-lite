"""A lane held at a tool-permission prompt: the block under its row with Allow, Deny and Open session.

Called from test_board_plan_card.py, whose board and lane it reuses: approving a
plan in Copilot's Interactive mode is what makes the lane ask for permission.
The server half (the log and screen readers, the route's refusals, what is
typed) is covered by tests/unit/sessions/test_permission_prompt.py against
screens Copilot CLI 1.0.128 painted.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Dict, List

from playwright.sync_api import Page, expect

from tests.e2e._contrast import contrast_ratio
from tests.e2e.fixtures.waits import stable_eval, wait_until

ASKS = "Run the requested Python command"


def ask(served: Dict[str, Any], request_id: str) -> None:
    """The server's board now carries a lane waiting on ``request_id``."""
    served["body"] = copy.deepcopy(served["body"])
    card = served["body"]["columns"]["your_turn"][0]
    card["summary"].update(
        plan=None, line=f"Waiting for permission: {ASKS}", needs="Approve or deny it in the session",
        permission={"id": request_id, "what": ASKS})


def route_answers(page: Page, served: Dict[str, Any], sid: str) -> List[Dict[str, Any]]:
    """Answer the permission route as the server would: Allow lets the lane ask again,
    Deny leaves nothing waiting."""
    posts: List[Dict[str, Any]] = []

    def _answer(route) -> None:
        posts.append(json.loads(route.request.post_data or "{}"))
        if posts[-1]["action"] == "allow":
            ask(served, "req-2")
        else:
            served["body"] = copy.deepcopy(served["body"])
            served["body"]["columns"]["your_turn"][0]["summary"]["permission"] = None
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "action": posts[-1]["action"], "confirmed": True}))

    page.route(re.compile(rf".*/api/claude-code/sessions/{sid}/permission$"), _answer)
    return posts


def check_block(page: Page, row: str, posts: List[Dict[str, Any]]) -> None:
    """The block reads in both themes with Open session on one line; Allow posts the request the
    block shows and the block follows the server's board to the lane's next request; Deny
    posts that one and the block goes."""
    block = page.locator(row + " .board-permission")
    expect(block).to_have_count(1)
    expect(block.locator(".board-plan-head")).to_have_text("Waiting for permission")
    expect(block.locator(".board-plan-text")).to_have_text(ASKS)
    buttons = block.locator(".board-plan-btn")
    expect(buttons).to_have_text(["Allow", "Deny", "Open session"])
    expect(block.locator('[data-row-action="decision"]')).to_have_text(["Allow", "Deny"])
    assert stable_eval(buttons.nth(2), """el => {
      const r = document.createRange(); r.selectNodeContents(el);
      return r.getClientRects().length === 1;
    }"""), "Open session wrapped onto two lines"

    root = page.locator("html")
    theme = root.get_attribute("data-theme")
    for shown in ("light", "dark"):
        root.evaluate("(el, t) => el.setAttribute('data-theme', t)", shown)
        for i in range(3):
            ratio = contrast_ratio(buttons.nth(i))
            assert ratio >= 4.5, f"{shown}: {buttons.nth(i).inner_text()} reads {ratio:.2f}:1"
    root.evaluate("(el, t) => el.setAttribute('data-theme', t)", theme)

    buttons.nth(0).click()
    wait_until(page, lambda: len(posts) == 1, "the allow POST")
    assert posts[0] == {"action": "allow", "request_id": "req-1"}
    expect(page.locator(".toast")).to_contain_text("Allowed once")
    expect(block).to_have_attribute("data-permission-id", "req-2")  # the lane asked again

    block.locator(".board-plan-btn").nth(1).click()
    wait_until(page, lambda: len(posts) == 2, "the deny POST")
    assert posts[1] == {"action": "deny", "request_id": "req-2"}
    expect(page.locator(".toast")).to_contain_text("Denied")
    expect(block).to_have_count(0)
    expect(page.locator(row)).to_have_count(1)
