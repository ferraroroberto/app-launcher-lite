"""The lane cards' summary lines: served on a Board payload and read back from the page."""

from __future__ import annotations

import copy

from playwright.sync_api import Page, expect

from tests.e2e.fixtures.waits import stable_eval

MR = "https://forge.example/group/repo-a/-/merge_requests/12"
LONG_NEEDS = "Which of the two storage engines should the notes lane use, and may it migrate the old rows?"
WORKING = '.board-list[data-col="claude_turn"] li.board-item-session'
STOPPED = '.board-list[data-col="your_turn"] li.board-item-session'


def with_summaries(payload: dict) -> dict:
    """``payload`` with a working lane that says what it does, one whose line is unknown, and a stopped one."""
    working = payload["columns"]["claude_turn"][0]
    quiet = copy.deepcopy(working)
    quiet.update(session_id="s-quiet", live_title="quiet lane")
    working["summary"] = {
        "ref": "repo-f#66", "tone": "doing", "needs": None, "mr": None,
        "line": "Drafting the report, 3 of 5 sections.",
    }
    quiet["summary"] = {"ref": None, "tone": None, "line": None, "needs": None, "mr": None}
    payload["columns"]["claude_turn"].append(quiet)
    payload["columns"]["your_turn"][0]["summary"] = {
        "ref": "repo-a#9", "tone": "stopped", "mr": {"number": 12, "url": MR},
        "line": "Stopped: needs an e2e suite or relaxed criteria.", "needs": LONG_NEEDS,
    }
    return payload


def check_summaries(page: Page) -> None:
    """A working lane shows its issue, its state as a plain word and what it does; a stopped one why it
    stopped, what it asks of the owner and a link to its merge request; a lane whose line
    could not be read says so."""
    working = page.locator(WORKING).first
    expect(working.locator(".board-card-title")).to_have_text("repo-f#66")
    expect(working.locator(".board-state-chip")).to_have_count(0)
    expect(working.locator(".action-row-meta-text")).to_have_text("repo-f · working")
    expect(working.locator(".board-card-line")).to_have_text("Drafting the report, 3 of 5 sections.")
    expect(working.locator(".board-card-mr")).to_have_count(0)
    expect(page.locator(WORKING).nth(1).locator(".board-card-line")).to_have_text("no summary")

    stopped = page.locator(STOPPED).first
    expect(stopped.locator(".board-card-title")).to_have_text("repo-a#9")
    expect(stopped.locator(".board-state-chip")).to_have_text("needs you")
    expect(stopped.locator(".board-card-line")).to_have_text("Stopped: needs an e2e suite or relaxed criteria.")
    needs = stopped.locator(".board-card-needs")
    expect(needs).to_have_text("Needs you: " + LONG_NEEDS)
    # The question wraps in full: no ellipsis hides any of it on a phone.
    assert stable_eval(needs, "el => el.scrollWidth <= el.clientWidth && getComputedStyle(el).whiteSpace !== 'nowrap'")
    expect(stopped.locator("a.board-card-mr")).to_have_attribute("href", MR)
    # The link sits beside the row's button, never inside it.
    expect(stopped.locator("button.board-card a")).to_have_count(0)
