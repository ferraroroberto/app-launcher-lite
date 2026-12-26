"""Settings > Phone access, walked inside the Settings sheets test: the sheet draws the code,
the address in use and each hostname's verdict (the route is faked, so the run never depends
on this PC's adapters or DNS), and a read that fails says so."""

from __future__ import annotations

import json

from playwright.sync_api import Page, expect

from tests.e2e.fixtures.ui import close_settings_sheets, open_settings_sheet

_SQUARE = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><path d="M0 0h9v9H0z"/></svg>'
_FOUND = {
    "address": "10.9.0.4", "url": "https://10.9.0.4:8465/", "qr_svg": _SQUARE,
    "other_addresses": ["100.64.0.9"], "adapters_read": True, "this_pc_only": False,
    "token_set": True, "password_set": True, "terminal_closed": True,
    "hostnames": [
        {"name": "pc.corp.example", "source": "tailnet_host in config.json", "verdict": "stale",
         "resolved": ["10.9.0.200"], "url": "https://pc.corp.example:8465/"},
        {"name": "other.corp.example", "source": "this PC's name", "verdict": "unknown",
         "resolved": [], "url": "https://other.corp.example:8465/"},
    ],
}


def walk_phone_access_sheet(page: Page) -> None:
    replies = [{"status": 200, "body": json.dumps(_FOUND)}, {"status": 500, "body": "{}"}]
    page.route(
        "**/api/phone-access",
        lambda route: route.fulfill(content_type="application/json", **replies.pop(0)),
    )
    body = page.locator("#phoneBody")
    try:
        open_settings_sheet(page, "phoneSheet")
        expect(body.locator("img.phone-qr")).to_have_attribute("alt", "QR code for https://10.9.0.4:8465/")
        expect(body.locator(".chip")).to_have_text(["Points elsewhere", "Not checked"])
        expect(body).to_contain_text("Terminals stay closed")
        close_settings_sheets(page)
        open_settings_sheet(page, "phoneSheet")
        expect(body).to_have_text("Not confirmed: the launcher did not answer.")
    finally:
        close_settings_sheets(page)
        page.unroute("**/api/phone-access")
