"""Settings > Email, walked inside the Settings sheets test: the switch is off by default,
turning it on shows folder-explorer's live state in words (the status route is faked, so the
run never depends on a folder-explorer on this PC), a state that is not Available says so with
its reason, and turning it off hides the line and saves off."""

from __future__ import annotations

from typing import Any, Dict

from playwright.sync_api import Page, Route, expect

from tests.e2e.fixtures.pages import loopback
from tests.e2e.fixtures.sessions import auth_headers
from tests.e2e.fixtures.ui import close_settings_sheets, open_settings_sheet


def _saved(base_url: str, auth_token: str) -> bool:
    cfg = loopback("GET", base_url + "/api/config", headers=auth_headers(auth_token)).json()
    return cfg["email"]["enabled"]


def walk_email_sheet(page: Page, base_url: str, auth_token: str) -> None:
    status: Dict[str, Any] = {"enabled": True, "state": "not-answering",
                              "reason": "did not answer at the fake address", "base_url": None}
    page.route("**/api/email/status", lambda route: _fulfill(route, status))
    row = page.locator('#paneSettings [data-settings-value="email"]')
    toggle, line = page.locator("#emailToggle"), page.locator("#emailState")
    try:
        open_settings_sheet(page, "emailSheet")
        expect(toggle).to_have_attribute("aria-checked", "false")
        expect(line).to_be_hidden()
        expect(row).to_have_text("Off")
        assert _saved(base_url, auth_token) is False

        toggle.click()
        expect(toggle).to_have_attribute("aria-checked", "true")
        expect(line).to_have_text("Folder Explorer not answering: did not answer at the fake address")
        assert _saved(base_url, auth_token) is True

        status.update(state="not-set-up", reason="no email folders are set")
        close_settings_sheets(page)
        expect(row).to_have_text("On")
        open_settings_sheet(page, "emailSheet")
        expect(line).to_have_text("Email not set up there: no email folders are set")

        status.update(state="available", reason=None, base_url="http://127.0.0.1:1")
        close_settings_sheets(page)
        open_settings_sheet(page, "emailSheet")
        expect(line).to_have_text("Available")

        toggle.click()
        expect(toggle).to_have_attribute("aria-checked", "false")
        expect(line).to_be_hidden()
        assert _saved(base_url, auth_token) is False
        expect(row).to_have_text("Off")
    finally:
        page.unroute("**/api/email/status")
        close_settings_sheets(page)


def _fulfill(route: Route, status: Dict[str, Any]) -> None:
    route.fulfill(json=status)
