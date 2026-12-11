"""Settings > Notifications, walked at the end of the Settings sheets test: the
urgent switches show only while quiet hours are on, and each tap saves
the device's whole urgent set through the prefs route and paints what the server
answered.

The gate's webapp is not the installed launcher and a headless engine refuses
push, so the browser's push APIs and the four /api/web-push routes are stubbed;
the server's own handling of ``urgent`` is pinned by tests/api/web_push.

The walk ends on the usage log's push outcomes: a device switched off and on,
and a page opened by the real service worker's notification click.
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, Route, expect

from tests.e2e.fixtures.usage_events import capture_taps
from tests.e2e.fixtures.waits import wait_until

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
  const endpoint = 'https://push.example.test/send/e2e';
  const make = () => ({ endpoint, toJSON: () => ({ endpoint }), unsubscribe: async () => { sub = null; return true; } });
  let sub = make();
  Notification.requestPermission = async () => 'granted';
  const reg = { pushManager: {
    getSubscription: async () => sub,
    subscribe: async () => {
      if (window.__pushRefused) throw new Error('refused by the test');
      sub = make();
      return sub;
    },
  } };
  pin(navigator, 'serviceWorker', { getRegistration: async () => reg, register: async () => reg });
  if (!('PushManager' in window)) window.PushManager = function () {};
})();
"""


def _json(route: Route, body: dict) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


# Hands the served worker a push, taps the notification it showed, and returns
# the address it opened.
_TAP_NOTIFICATION = """async (payload) => {
  const source = await (await fetch('/push-sw.js')).text();
  const on = {}, shown = [], opened = [];
  let done;
  const waitUntil = (p) => { done = p; };
  new Function('self', source)({
    location: window.location,
    addEventListener: (name, fn) => { on[name] = fn; },
    registration: { showNotification: async (title, options) => { shown.push(options); } },
    clients: { matchAll: async () => [], openWindow: async (url) => { opened.push(url); } },
  });
  on.push({ data: { json: () => payload }, waitUntil });
  await done;
  on.notificationclick({ notification: { close() {}, data: shown[0].data }, waitUntil });
  await done;
  return opened[0];
}"""


def _walk_push_events(page: Page, base_url: str, sent, prefs: dict) -> None:
    """Only what the server confirmed is counted; a notification's address
    counts one open and leaves no marker behind."""
    answers = [500, 200]
    page.route(re.compile(r".*/api/web-push/unsubscribe$"), lambda r: _json(r, {"removed": True}))
    page.route(re.compile(r".*/api/web-push/subscribe$"),
               lambda r: r.fulfill(status=answers.pop(0), json={"prefs": prefs}))
    device = page.locator("#webPushDeviceToggle")
    device.click()
    expect(device).to_have_attribute("aria-checked", "false")
    assert sent("push.") == ["push.unsubscribed"]

    page.evaluate("window.__pushRefused = true")
    device.click()
    expect(page.locator("#webPushStatus")).to_contain_text("could not subscribe")
    page.evaluate("window.__pushRefused = false")
    device.click()
    wait_until(page, lambda: len(answers) == 1, "the failed subscribe")
    expect(device).to_have_attribute("aria-checked", "false")
    assert sent("push.") == ["push.unsubscribed"], "a refused or failed subscribe was counted"
    device.click()
    expect(device).to_have_attribute("aria-checked", "true")
    assert sent("push.") == ["push.unsubscribed", "push.subscribed"]

    opened = page.evaluate(_TAP_NOTIFICATION, {"url": "/?board=chief", "kind": "chief_question"})
    assert opened.endswith("/?board=chief&from=push&kind=chief_question"), opened
    page.goto(opened, wait_until="domcontentloaded")
    expect(page).to_have_url(base_url.rstrip("/") + "/")
    wait_until(page, lambda: len(sent("push.open")) > 0, "the push open event", interval_ms=100)
    page.reload(wait_until="domcontentloaded")
    expect(page.locator("#tabBoard")).to_be_visible()
    assert sent("push.open") == ["push.open.chief_question"]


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

    sent = capture_taps(page)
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
    _walk_push_events(page, base_url, sent, prefs)
