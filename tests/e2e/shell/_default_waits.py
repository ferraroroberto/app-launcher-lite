"""The suite's bare waits outlast the 5 s a loaded computer can exceed."""

from __future__ import annotations

import inspect

from playwright.sync_api import Page, expect

from tests.e2e.fixtures.waits import DEFAULT_TIMEOUT_MS, wait_until

# Just past 5 s, so the check costs as little as it can.
_LATE_ELEMENT_PAGE = """<script>setTimeout(() => {
  document.body.append(Object.assign(document.createElement('p'), {id: 'late', textContent: 'here'}));
}, 5500);</script>"""


def check_default_waits(page: Page) -> None:
    """A bare ``expect`` and a bare ``wait_until`` get the suite's one default."""
    page.set_content(_LATE_ELEMENT_PAGE)
    expect(page.locator("#late")).to_be_visible()
    assert inspect.signature(wait_until).parameters["timeout_ms"].default == DEFAULT_TIMEOUT_MS
