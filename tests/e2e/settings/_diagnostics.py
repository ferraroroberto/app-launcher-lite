"""Settings > Diagnostics, walked inside the Settings sheets test: the forced restarts are read
each time the sheet opens, a full list of the longest ones shows whole on one phone screen, and
a failed read is said, never shown as an empty list. The route is faked; the incident is invented."""

from __future__ import annotations

from playwright.sync_api import Page, expect

from src.monitoring import heal_incidents
from tests.e2e.fixtures.ui import close_settings_sheets, open_settings_sheet

INCIDENT = heal_incidents.page_row({
    "at": "2026-03-04T11:00:00+01:00", "saw": "not answering for 13 min", "trigger": "restart failed",
    "error": "SystemError: <class 'OSError'> returned a result with an exception set",
    "stall": "selectors.py:314 _select (dump 03-04 10:47)", "outcome": "No answer after 2 min",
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
