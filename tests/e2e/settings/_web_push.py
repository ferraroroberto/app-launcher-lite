"""Settings > Notifications, walked at the end of the Settings sheets test: the
urgent switches show only while quiet hours are on, and each tap saves
the device's whole urgent set through the prefs route and paints what the server
answered.

The gate's webapp is not the installed launcher and a headless engine refuses
push, so the browser's push APIs and the four /api/web-push routes are stubbed;
the server's own handling of ``urgent`` is pinned by tests/api/web_push.
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, Route, expect

_KINDS = ("chief_question", "session_needs_you", "job_failed", "lane_merged")

# A secure page with a granted permission and one existing subscription, before the
# app's code runs: the Mac nightly serves plain HTTP, where the browser would hide the switches.
_PUSH_STUBS = """
(() => {
  const pin = (obj, name, value) => Object.defineProperty(obj, name, { configurable: true, get: () => value });
  pin(window, 'isSecureContext', true);
  pin(navigator, 'standalone', true);
  if (typeof Notification === 'undefined') window.Notification = function () {};
  pin(Notification, 'permission', 'granted');
  const sub = { endpoint: 'https://push.example.test/send/e2e', toJSON: () => ({ endpoint: 'https://push.example.test/send/e2e' }) };
  const reg = { pushManager: { getSubscription: async () => sub } };
  pin(navigator, 'serviceWorker', { getRegistration: async () => reg, register: async () => reg });
  if (!('PushManager' in window)) window.PushManager = function () {};
})();
"""


def _json(route: Route, body: dict) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def walk_urgent_switches(page: Page, base_url: str) -> None:
    prefs = {
        "kinds": {k: True for k in _KINDS},
        "quiet": {"on": False, "start": "23:00", "end": "06:30"},
        "urgent": [],
    }
    saved: list[dict] = []

    def prefs_route(route: Route) -> None:
        body = json.loads(route.request.post_data or "{}")
        saved.append(body)
        if "quiet" in body:
            prefs["quiet"]["on"] = body["quiet"]["on"]
        if "urgent" in body:
            prefs["urgent"] = [k for k in body["urgent"] if k in _KINDS]
        _json(route, {"prefs": prefs})

    page.add_init_script(_PUSH_STUBS)
    page.route(re.compile(r".*/api/web-push$"), lambda r: _json(r, {"sends": True, "public_key": "stub"}))
    page.route(re.compile(r".*/api/web-push/device$"), lambda r: _json(r, {"subscribed": True, "prefs": prefs}))
    page.route(re.compile(r".*/api/web-push/prefs$"), prefs_route)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator(".pane:not([hidden]) .settings-open-btn").first.click()
    expect(page.locator("#webPushQuietToggle")).to_be_visible()

    rows = page.locator("[data-web-push-urgent]")
    expect(page.locator("#webPushStatus")).to_be_hidden()
    expect(rows.locator(".toggle:visible")).to_have_count(0)

    page.locator("#webPushQuietToggle").click()
    expect(rows.locator(".toggle:visible")).to_have_count(len(_KINDS))
    expect(rows.locator(".toggle[aria-checked='true']")).to_have_count(0)

    chief = page.locator('[data-web-push-urgent="chief_question"] .toggle')
    chief.click()
    expect(chief).to_have_attribute("aria-checked", "true")
    assert saved[-1] == {"endpoint": "https://push.example.test/send/e2e", "urgent": ["chief_question"]}
    page.locator('[data-web-push-urgent="job_failed"] .toggle').click()
    expect(rows.locator(".toggle[aria-checked='true']")).to_have_count(2)
    assert saved[-1]["urgent"] == ["chief_question", "job_failed"]

    chief.click()
    expect(chief).to_have_attribute("aria-checked", "false")
    assert saved[-1]["urgent"] == ["job_failed"]

    # Read back on reload, and gone with the quiet hours switch.
    page.reload(wait_until="domcontentloaded")
    page.locator(".pane:not([hidden]) .settings-open-btn").first.click()
    expect(page.locator('[data-web-push-urgent="job_failed"] .toggle')).to_have_attribute("aria-checked", "true")
    page.locator("#webPushQuietToggle").click()
    expect(rows.locator(".toggle:visible")).to_have_count(0)
