"""The Board's Leftover worktrees card: the rows, See changes, Keep and Remove.

Hermetic: the section and every worktree route are made up, so nothing reaches
a real folder. Covered: each row's words, an unknown row shown as unknown, See
changes in the read-only overlay, Remove asking again and naming what is lost,
Keep dropping the row, then an unavailable sweep drawn as a dash, never zero.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.board._chief_support import (
    _board_payload,
    _mock_board,
    _open_board,
)

pytestmark = pytest.mark.smoke


def _item(wid: str, number: int, **extra) -> dict:
    return {
        "id": wid, "name": f"demo-repo-wt-{number}", "repo": "demo-repo", "number": number,
        "state": "has-work", "why": "", "branch": f"feat/{number}", "files": 4, "unpushed": 2,
        "ahead": 2, "last_touched": "2026-11-20T10:00:00+00:00", "mark": "m" + wid, "issue": "closed",
        "closed_at": "2026-11-21T12:00:00Z", "can_view": True, "can_remove": True, **extra,
    }


def _job(state: str, *results: dict) -> dict:
    return {"run": 1, "state": state, "current": "aaa" if state == "running" else None,
            "results": list(results), "error": None}


def test_leftover_worktrees_are_read_kept_and_removed_only_after_asking(
    authed_page: Page, base_url: str,
) -> None:
    page = authed_page
    first = _item("aaa", 12)
    second = _item("bbb", 13, state="unknown", why="PR state not established", files=None, mark=None,
                   issue="open", closed_at=None)
    served = {"state": "ok", "reason": "", "items": [first, second], "kept": 0}
    posts: list = []

    def decide(route) -> None:
        action = route.request.url.rsplit("/", 1)[-1]
        posts.append((action, json.loads(route.request.post_data)))
        if action == "remove":
            served.update(removal=_job("running"))
        else:
            served.update(items=[second], kept=1)
        route.fulfill(json=served)

    _mock_board(page, _board_payload(with_chief=False))
    page.route(re.compile(r".*/api/board/worktrees(?:\?.*)?$"), lambda route: route.fulfill(json=served))
    page.route(re.compile(r".*/api/board/worktrees/aaa/(keep|remove)$"), decide)
    page.route(re.compile(r".*/api/board/worktrees/aaa/changes$"), lambda route: route.fulfill(json={
        "id": "aaa", "name": "demo-repo-wt-12", "branch": "feat/12", "counts": {"files": 1},
        "files": [{"path": "a.txt", "status": "M", "staged": False}],
    }))
    _open_board(page, base_url)

    card = page.locator("#boardWorktrees")
    expect(card.locator(".board-worktrees-count")).to_have_text("2")
    card.locator("summary").click()
    rows = card.locator(".board-worktree")
    expect(rows.first).to_contain_text("demo-repo, #12")
    expect(rows.first).to_contain_text("4 files changed, 2 unpushed commits")
    expect(rows.first).to_contain_text("Issue closed 21 Nov, nothing pushed")
    expect(rows.nth(1)).to_contain_text("Unknown")
    expect(rows.nth(1)).to_contain_text("Contents unknown")
    expect(rows.nth(1)).to_contain_text("PR state not established")
    expect(page.locator('[data-surface="board.worktrees"]')).to_be_visible()
    page.locator('[data-surface="board.worktrees"]').scroll_into_view_if_needed()
    surface(page, "board.worktrees")

    rows.first.get_by_role("button", name="See changes").click()
    overlay = page.locator("#changesOverlay")
    expect(overlay.locator(".chg-file")).to_have_count(1)
    expect(overlay.locator(".chg-row-kebab")).to_have_count(0)  # nothing to discard here
    overlay.locator("#changesClose").click()

    rows.first.get_by_role("button", name="Remove").click()
    confirm = page.locator("#confirmDialog")
    expect(confirm).to_contain_text("Lost for good: 4 changed files")
    expect(confirm).to_contain_text("2 unpushed commits will then exist only on the local branch feat/12")
    confirm.locator("#confirmDialogClose").click()
    expect(confirm).to_be_hidden()
    assert posts == []

    # The removal is a job: its row follows it and ends with the helper's reason.
    rows.first.get_by_role("button", name="Remove").click()
    confirm.get_by_role("button", name="Remove worktree").click()
    expect(rows.first.get_by_role("button", name="Removing…")).to_be_disabled()
    reason = "It holds 1 commit not merged anywhere."
    served.update(removal=_job("done", {
        "id": "aaa", "repo": "demo-repo", "number": 12, "index": 0, "outcome": "kept", "reason": reason}))
    expect(rows.first.locator(".board-worktree-result")).to_have_text(reason)
    expect(card.locator(".board-worktrees-summary")).to_have_text("demo-repo, #12 kept: " + reason)

    rows.first.get_by_role("button", name="Keep").click()
    expect(rows).to_have_count(1)
    expect(card.locator(".board-worktrees-line")).to_contain_text("1 kept one is hidden")
    assert posts == [("remove", {"mark": "maaa"}), ("keep", {"mark": "maaa"})]

    served.update(state="unavailable", reason="No sweep here.", items=[], kept=0)
    page.locator("#boardRefresh").click()
    expect(card.locator(".board-worktrees-count")).to_have_text("—")
    expect(card.locator(".board-worktrees-line")).to_have_text("Worktrees unavailable. No sweep here.")

