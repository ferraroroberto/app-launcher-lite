"""The chief's plan card: Clear merged, and what it shows while the prune is in flight."""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from src.chief.planning import plan as chief_plan
from tests.e2e import _fake_clock
from tests.e2e.board._chief_support import (
    _QUESTIONS,
    _board_payload,
    _mock_board,
    _open_board,
    _route_plan_from,
)
from tests.e2e.fixtures.waits import stable_read, wait_until

pytestmark = pytest.mark.smoke


@pytest.mark.iphone
def test_clear_merged_button_clears_only_merged_rows(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#1866: "Clear merged (N)" shows only while merged rows exist; the tap
    posts the prune, toasts the count and the re-read card drops those rows
    and the button. Lanes, other rows and questions stay. While the POST is in
    flight a toast says so and the button is busy and off, across a poll's
    rebuild; a failure gives the button back (#1513)."""
    _mock_board(authed_page, _board_payload(with_chief=True))
    f = tmp_path / "chief-plan.json"
    rows = [
        {"repo": "app-launcher", "ref": "#1", "title": "shipped one", "status": "merged"},
        {"repo": "app-launcher", "ref": "#2", "title": "in flight", "status": "building"},
        {"repo": "fleet-config", "ref": "#3", "title": "shipped two", "status": "merged"},
    ]

    def write_plan(updated_at: str) -> dict:
        f.write_text(_json.dumps({
            "version": 1, "updated_at": updated_at,
            "lanes": [{"repo": "app-launcher", "session": "s-a", "item": "#2", "status": "building"}],
            "queue": rows, "waiting_on_owner": _QUESTIONS,
        }), encoding="utf-8")
        return chief_plan.read_chief_plan(f, "octo")

    current = {"plan": write_plan("2026-10-25T09:00:00Z")}
    _route_plan_from(authed_page, current)
    held: list = []

    def _prune(route) -> None:
        rows[:] = [r for r in rows if r["status"] != "merged"]
        current["plan"] = write_plan("2026-10-25T09:05:00Z")
        route.fulfill(json={"pruned": 2})

    authed_page.route(re.compile(r".*/api/board/chief-plan/prune$"), lambda route: held.append(route))
    _fake_clock.install(authed_page)
    _open_board(authed_page, base_url)
    plan_body = authed_page.locator("#boardChiefPlan .board-plan-body")
    button = plan_body.locator(".board-clear")
    expect(button).to_have_text("Clear merged (2)")
    box = stable_read(button.bounding_box)
    assert box and box["height"] >= 44, f"clear button under the 44px tap floor: {box}"

    toast = authed_page.locator("#toast")

    def assert_clearing(posts: int) -> None:
        wait_until(authed_page, lambda: len(held) == posts, "the prune POST")
        expect(toast).to_have_text("Clearing merged items…")
        expect(button).to_be_disabled()
        expect(button).to_have_attribute("aria-busy", "true")

    button.click()
    assert_clearing(1)
    button.dispatch_event("click")
    # A poll that rebuilds the card keeps the new button off.
    rows[1]["title"] = "still in flight"
    current["plan"] = write_plan("2026-10-25T09:01:00Z")
    _fake_clock.jump_interval(authed_page, 5000)
    expect(plan_body).to_contain_text("still in flight")
    assert_clearing(1)

    held[0].fulfill(status=409, json={"detail": "plan unreadable"})
    expect(toast).to_have_text("Could not clear merged items: plan unreadable")
    expect(button).to_be_enabled()
    expect(button).not_to_have_attribute("aria-busy", "true")

    button.click()
    assert_clearing(2)
    _prune(held[1])
    expect(toast).to_have_text("Cleared 2 merged items")
    expect(button).to_have_count(0)
    expect(plan_body).not_to_contain_text("shipped")
    expect(plan_body).to_contain_text("in flight")
    expect(plan_body.locator("li.board-plan-waiting")).to_have_count(3)
    assert [r.request.method for r in held] == ["POST", "POST"]
