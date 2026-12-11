"""The Board's "Since you last looked" card, as the answer-sheet test checks it.

Hermetic: /api/board/chief-journal is mocked with made-up entries and the
look stamp is captured, so nothing reads or writes the owner's real journal.
Covered across the helpers: new entries newest first with a kind chip and a
linked ref and no Clear button (the older one is never listed), the one-line
state once a look moves them out of sight, the card stamping that look itself
once seen (and not while off screen, on a hidden page or with no passkey token),
an unreadable journal as a quiet line, and no journal as a hidden card.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e.board._chief_support import _open_board
from tests.e2e.fixtures.waits import wait_until

# A test-owned ``document.hidden``, and the card pushed below the fold while
# ``e2e.journalAway`` is set, so it is off screen from its first paint.
_SIGHT = """(() => {
  let hidden = false;
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
  window.__setHidden = (v) => { hidden = v; document.dispatchEvent(new Event('visibilitychange')); };
  document.addEventListener('DOMContentLoaded', () => {
    if (!sessionStorage.getItem('e2e.journalAway')) return;
    const style = document.createElement('style');
    style.id = 'e2e-away';
    style.textContent = '#boardJournal { margin-top: 200vh !important; }';
    document.head.appendChild(style);
  });
})();"""
# An observer made now reports after the card's own has, in the same frame.
_SIGHTED = """el => new Promise((done) => {
  const probe = new IntersectionObserver(() => { probe.disconnect(); done(); });
  probe.observe(el);
})"""


def _stamp(minutes_ago: int) -> str:
    moment = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _entry(minutes_ago: int, kind: str, ref: str, text: str, *, new: bool) -> dict:
    url = f"https://gitlab.com/octo/{ref.replace('#', '/issues/')}" if ref else ""
    return {"ts": _stamp(minutes_ago), "kind": kind, "ref": ref, "text": text,
            "ref_url": url, "new": new}


def _journal(*entries: dict) -> dict:
    return {
        "state": "ok", "entries": list(entries),
        "new_count": sum(1 for e in entries if e["new"]), "last_look": _stamp(30),
    }


def serve_journal(page: Page) -> tuple:
    """Serve a journal of two new entries and an older one; a captured look
    stamp turns them all old, as the server's does. Returns ``(served, stamps)``."""
    served = {"body": _journal(
        {**_entry(2, "merged", "demo-repo#12", "merged: made-up change", new=True), "actor": "autopilot"},
        _entry(9, "asked", "", "waiting on a made-up answer", new=True),
        _entry(45, "dispatched", "demo-repo#11", "lane for an older item", new=False),
    )}
    stamps: list = []

    def _look(route):
        stamps.append(route.request.method)
        served["body"] = _journal(*(dict(e, new=False) for e in served["body"]["entries"]))
        route.fulfill(json={"last_look": _stamp(0)})

    page.route(
        re.compile(r".*/api/board/chief-journal$"),
        lambda route: route.fulfill(json=served["body"]),
    )
    page.route(re.compile(r".*/api/board/chief/journal/looked$"), _look)
    return served, stamps


def assert_new_entries(page: Page) -> None:
    card = page.locator("#boardJournal")
    expect(card).to_be_visible()
    expect(card.locator(".board-journal-count")).to_have_text("2")
    rows = card.locator(".board-journal-row")
    expect(rows).to_have_count(2)
    expect(rows.nth(0).locator(".action-row-title")).to_have_text("merged: made-up change")
    expect(rows.nth(0).locator(".board-journal-kind")).to_have_text("merged")
    expect(rows.nth(0).locator(".action-row-meta-text")).to_have_text("demo-repo#12")
    expect(rows.nth(0).locator(".action-row-meta-tail")).to_contain_text("min ago")
    expect(rows.nth(1).locator(".board-journal-kind")).to_have_text("asked")
    # The autopilot's entry says so; the chief's own carries no such chip.
    expect(rows.nth(0).locator(".board-journal-auto")).to_have_text("auto")
    expect(rows.nth(1).locator(".board-journal-auto")).to_have_count(0)
    # A ref opens its issue; an entry with no ref reports and does nothing.
    expect(rows.nth(0)).to_have_class(re.compile(r"\bis-link\b"))
    expect(rows.nth(1)).not_to_have_class(re.compile(r"\bis-link\b"))
    # The older entry is never listed, and there is nothing to tap away.
    expect(card.get_by_role("button", name=re.compile("Clear|Show"))).to_have_count(0)


def assert_a_look_quiets_the_card(page: Page, stamps: list, before: int) -> None:
    """After the answer sheet's Done: one more stamp went out and nothing is new."""
    card = page.locator("#boardJournal")
    expect(card).to_have_attribute("data-quiet", "true")
    assert stamps[before:] == ["POST"], stamps
    _assert_quiet(card)


def _assert_quiet(card) -> None:
    expect(card.locator(".board-journal-line")).to_have_text("Nothing new since you last looked.")
    expect(card.locator(".board-journal-count")).to_have_text("")
    expect(card.locator(".board-journal-row")).to_have_count(0)
    expect(card.get_by_role("button")).to_have_count(0)


def assert_a_seen_card_clears_itself(page: Page, base_url: str, served: dict, stamps: list) -> None:
    """The card stamps the look once, only when it has been on screen for the
    dwell, and keeps its entries until the Board tab is left. Installs a fake
    clock and reloads."""
    card = page.locator("#boardJournal")
    rows = card.locator(".board-journal-row")
    served["body"] = _journal(
        _entry(3, "merged", "demo-repo#14", "merged: another made-up change", new=True),
        _entry(4, "asked", "", "another made-up question", new=True),
    )
    before = len(stamps)
    page.add_init_script(_SIGHT)
    _fake_clock.install(page)
    page.evaluate("sessionStorage.setItem('e2e.journalAway', '1')")
    _open_board(page, base_url)
    expect(rows).to_have_count(2)
    rows.first.evaluate(_SIGHTED)
    _fake_clock.advance(page, 10_000)
    assert stamps[before:] == [], "an off-screen card was stamped"

    page.evaluate("window.__setHidden(true)")
    page.evaluate("sessionStorage.removeItem('e2e.journalAway'); document.getElementById('e2e-away').remove()")
    rows.first.evaluate("el => el.scrollIntoView({ block: 'center' })")
    rows.first.evaluate(_SIGHTED)
    _fake_clock.advance(page, 10_000)
    assert stamps[before:] == [], "a hidden page stamped the card"

    page.evaluate("window.__setHidden(false)")
    _fake_clock.advance(page, 3_500)
    wait_until(page, lambda: stamps[before:] == ["POST"], "the seen card's one look stamp")
    # Stamped, re-read as all old, and still painted for the rest of the visit.
    _fake_clock.advance(page, 15_000)
    expect(rows).to_have_count(2)
    expect(card.locator(".board-journal-count")).to_have_text("2")
    assert stamps[before:] == ["POST"], stamps

    page.locator("#tabClaude").click()
    page.locator("#tabBoard").click()
    _assert_quiet(card)
    _open_board(page, base_url)
    _assert_quiet(card)
    assert stamps[before:] == ["POST"], stamps
    _assert_no_token_no_stamp(page, base_url, served, stamps)


def _assert_no_token_no_stamp(page: Page, base_url: str, served: dict, stamps: list) -> None:
    """A device the passkey gates and that holds no token: seeing the card sends
    nothing, so no prompt can rise on its own."""
    gated = re.compile(r".*/api/webauthn/status$")
    page.route(gated, lambda route: route.fulfill(
        json={"configured": True, "enrollment_open": False, "devices": []}))
    # This browser is on loopback, which the gate lets through: leave that unread.
    status = re.compile(r".*/api/status$")
    page.route(status, lambda route: route.fulfill(status=503, json={}))
    served["body"] = _journal(_entry(1, "failed", "", "a made-up failure", new=True))
    before = len(stamps)
    with page.expect_response(gated):
        _open_board(page, base_url)
    row = page.locator("#boardJournal .board-journal-row")
    row.evaluate("el => el.scrollIntoView({ block: 'center' })")
    row.evaluate(_SIGHTED)
    _fake_clock.advance(page, 10_000)
    assert stamps[before:] == [], "a gated device with no token was stamped"
    page.unroute(gated)
    page.unroute(status)


def assert_unreadable_then_missing(page: Page, base_url: str, served: dict) -> None:
    """A journal the server cannot read is one muted line, a missing one hides the card."""
    card = page.locator("#boardJournal")
    served["body"] = {"state": "unreadable"}
    _open_board(page, base_url)
    expect(card.locator(".board-journal-line")).to_have_text("Journal unreadable.")
    expect(page.locator("#toast")).not_to_be_visible()
    served["body"] = {"state": "empty"}
    _open_board(page, base_url)
    expect(card).to_be_hidden()
