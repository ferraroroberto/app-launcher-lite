"""The first open's "stale" answer is asked again soon, never reported as a failure (#1400).

A snapshot gone old over an idle spell reads ``stale`` while the background
scan refreshes it. Called from a test that already has the Apps tab's other
reads mocked.
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, expect

from tests.e2e._fake_clock import advance, install
from tests.e2e.fixtures.waits import wait_until


def check_stale_probe_is_retried(page: Page) -> None:
    """Reload onto stale probe answers, then expect a retry well inside one poll."""
    answers: list = []
    scanned: list = []

    def _answer(route) -> None:
        answers.append(None)
        body = ({"listeners": [], "reason": None} if scanned
                else {"listeners": None, "reason": "stale"})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    pattern = re.compile(r".*/api/ports/probe$")
    page.unroute(pattern)
    page.route(pattern, _answer)
    install(page)
    page.reload(wait_until="domcontentloaded")
    page.locator("#tabApps").click()
    wait_until(page, lambda: len(answers) >= 1, "the first probe")
    # Waiting on the scan, not failed: "Could not check" is the error words.
    expect(page.locator("#otherPortsMeta")).to_have_text("Checking…")
    seen = len(answers)
    # Far short of the 5 s poll, so only the retry can send another read.
    advance(page, 400)
    assert len(answers) > seen, "a stale probe was not asked again within 400 ms"
    scanned.append(True)
    advance(page, 400)
    expect(page.locator("#otherPortsMeta")).to_have_text("None besides these")
