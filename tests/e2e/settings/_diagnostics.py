"""Settings > Diagnostics, walked inside the Settings sheets test: the forced restarts are read
each time the sheet opens, a full list of the longest ones shows whole on one phone screen, and
a failed read is said, never shown as an empty list. The lane wake trail under them fits one screen
too, at its fullest, and follows the Window picker. The routes are faked; the incident and the lanes are invented."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Locator, Page, Route, expect

from src.chief.lanes import wake_trail
from src.monitoring import heal_incidents
from tests.e2e.fixtures.ui import close_settings_sheets, open_settings_sheet

TRAIL = "**/api/lane-wake-trail?*"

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


def _trail(minutes: int, lanes: list, unreadable: tuple = ()) -> dict:
    return {"built_at": "2026-03-04T11:00:09", "minutes": minutes, "lanes": lanes, "more": 0,
            "unreadable": list(unreadable)}


def _walk_trail_window(page: Page, rows: Locator) -> None:
    """Each choice asks for its own window; a failed read keeps the time of the last good one."""
    def answer(route: Route) -> None:
        minutes = int(parse_qs(urlparse(route.request.url).query)["minutes"][0])
        route.fulfill(json=_trail(minutes, []))

    window = page.locator("#diagnosticsWindow")
    page.unroute(TRAIL)
    page.route(TRAIL, answer)
    for value, name in (("15", "last 15 minutes"), ("60", "last hour"), ("180", "last 3 hours")):
        window.select_option(value)
        expect(rows).to_have_text([f"Built at 11:00, covering the {name}.", "No lane turns in this window."])
    last = "Last read at 2026-03-04 11:00, covering the last 3 hours."
    page.unroute(TRAIL)
    page.route(TRAIL, lambda route: route.abort())
    window.select_option("15")
    expect(rows).to_have_text([f"Not known: the launcher did not answer.{last}"])
    page.unroute(TRAIL)
    page.route(TRAIL, lambda route: route.fulfill(status=500, json={"detail": "x"}))
    window.select_option("60")
    expect(rows).to_have_text([f"Not known: the launcher returned an error (HTTP 500).{last}"])


def walk_lane_trail(page: Page) -> None:
    rows = page.locator("#laneTrail li")
    before = page.viewport_size
    try:
        page.set_viewport_size({"width": 390, "height": 844})
        # At its fullest the list also counts the lanes left out, which is one row more.
        full = {**_trail(60, [LANE] * wake_trail.MAX_LANES), "more": 3}
        page.route(TRAIL, lambda route: route.fulfill(json=full))
        open_settings_sheet(page, "diagnosticsSheet")
        expect(rows).to_have_count(wake_trail.MAX_LANES + 2)
        expect(rows.last).to_have_text("3 older lanes not shown.")
        expect(rows.nth(1)).to_contain_text("A: turn end debounced, not published, quiet 1h 13m")
        expect(rows.nth(1)).to_contain_text("10:27 debounced (31s) · 10:26 published, "
            "ring failed (typed, but the chief started no turn), handled")
        spare = page.locator("#laneTrail").evaluate(
            "el => el.closest('.settings-sheet-body').clientHeight - el.getBoundingClientRect().height")
        assert spare >= 0, f"the full trail is {-spare:.0f}px taller than one screen of the sheet"
        close_settings_sheets(page)

        page.unroute(TRAIL)
        page.route(TRAIL, lambda route: route.fulfill(
            json=_trail(60, [], ("hook log",))))
        open_settings_sheet(page, "diagnosticsSheet")
        expect(rows).to_have_text(["Built at 11:00, covering the last hour.", "Not readable: hook log.", "Lanes unknown."])
        _walk_trail_window(page, rows)
    finally:
        page.unroute(TRAIL)
        close_settings_sheets(page)
        page.set_viewport_size(before)
