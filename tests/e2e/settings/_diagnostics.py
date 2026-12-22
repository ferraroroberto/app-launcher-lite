"""Settings > Diagnostics, walked inside the Settings sheets test: the forced restarts are read
each time the sheet opens, a full list of the longest ones shows whole on one phone screen, and
a failed read is said, never shown as an empty list. The lane wake trail under them fits one screen
too, at its fullest. The routes are faked; the incident and the lanes are invented."""

from __future__ import annotations

from playwright.sync_api import Page, expect

from src.chief import wake_trail
from src.monitoring import heal_incidents
from tests.e2e.fixtures.ui import close_settings_sheets, open_settings_sheet

INCIDENT = heal_incidents.page_row({
    "at": "2026-03-04T11:00:00+01:00", "saw": "not answering for 13 min", "trigger": "restart failed",
    "error": "SystemError: <class 'OSError'> returned a result with an exception set",
    "stall": "selectors.py:314 _select (dump 03-04 10:47)", "outcome": "No answer after 2 min",
    "cause": "Process alive, stuck in selectors.py:314 _select", "still": "port open, no answer, network down",
})


def walk_forced_restarts(page: Page) -> None:
    rows = page.locator("#healIncidents li")
    before = page.viewport_size
    try:
        page.set_viewport_size({"width": 390, "height": 844})
        incidents = [INCIDENT] * heal_incidents.MAX_INCIDENTS
        page.route("**/api/heal-incidents", lambda route: route.fulfill(json={"incidents": incidents}))
        open_settings_sheet(page, "diagnosticsSheet")
        expect(rows).to_have_count(heal_incidents.MAX_INCIDENTS)
        expect(rows.first.locator("div").first).to_have_text("Process alive, stuck in selectors.py:314 _select")
        expect(rows.first).to_contain_text("2026-03-04 11:00 · No answer after 2 min")
        overflow = page.locator("#healIncidents").evaluate(
            "el => el.getBoundingClientRect().bottom"
            " - el.closest('dialog').querySelector('.detail-actions').getBoundingClientRect().top")
        assert overflow <= 0, f"the last incident sits {overflow:.0f}px under the sheet's footer"
        close_settings_sheets(page)

        page.unroute("**/api/heal-incidents")
        page.route("**/api/heal-incidents", lambda route: route.fulfill(status=500, json={"detail": "x"}))
        open_settings_sheet(page, "diagnosticsSheet")
        expect(rows).to_have_text(["Not known: the launcher did not answer."])
    finally:
        page.unroute("**/api/heal-incidents")
        close_settings_sheets(page)
        page.set_viewport_size(before)


def _turn(at: str, verdict: str, **more: object) -> dict:
    return {"at": f"2026-03-04T{at}", "verdict": verdict, "since_s": None, "late_s": None, "ring": None, "ring_why": None, "chief": None, **more}


LANE = {
    "lane": "demo-repository#1234", "cause": "A", "idle_s": 4380, "ended": None, "earlier": 2,
    "why": "turn end debounced, not published, quiet 1h 13m",
    "turns": [_turn("10:27:09", "debounced", since_s=31),
              _turn("10:26:38", "published", ring="failed", ring_why="typed, but the chief started no turn",
                    chief="handled")],
}


def walk_lane_trail(page: Page) -> None:
    rows = page.locator("#laneTrail li")
    before = page.viewport_size
    try:
        page.set_viewport_size({"width": 390, "height": 844})
        full = {"lanes": [LANE] * wake_trail.MAX_LANES, "more": 0, "unreadable": []}
        page.route("**/api/lane-wake-trail", lambda route: route.fulfill(json=full))
        open_settings_sheet(page, "diagnosticsSheet")
        expect(rows).to_have_count(wake_trail.MAX_LANES)
        expect(rows.first).to_contain_text("A: turn end debounced, not published, quiet 1h 13m")
        expect(rows.first).to_contain_text("10:27 debounced (31s) · 10:26 published, "
            "ring failed (typed, but the chief started no turn), handled")
        spare = page.locator("#laneTrail").evaluate(
            "el => el.closest('.settings-sheet-body').clientHeight - el.getBoundingClientRect().height")
        assert spare >= 0, f"the full trail is {-spare:.0f}px taller than one screen of the sheet"
        close_settings_sheets(page)

        page.unroute("**/api/lane-wake-trail")
        page.route("**/api/lane-wake-trail", lambda route: route.fulfill(
            json={"lanes": [], "more": 0, "unreadable": ["hook log"]}))
        open_settings_sheet(page, "diagnosticsSheet")
        expect(rows).to_have_text(["Not readable: hook log.", "Lanes unknown."])
    finally:
        page.unroute("**/api/lane-wake-trail")
        close_settings_sheets(page)
        page.set_viewport_size(before)
