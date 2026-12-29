"""Regression pin for #1135: the Code tab's list-and-detail at 1100px and up.

design.md Layout, "Master-detail" (fleet-config#968): on a wide window the
session view opened from the Code tab used to cover the list it came from.
Now it docks into a detail pane beside the list (list : detail = 1 : 1.5 of
the space right of the rail), the row it shows keeps the accent tint, and
another row opens in place of it rather than closing it. With nothing open
the pane says so. Leaving the Code tab closes the view. Below 1100px the view
still covers the whole window.

Detached rows are used because a desktop tap on a full-control row opens its
own PC window instead (#282, test_edge_mirror_close.py); a detached
row's Chat is the in-page view on every device. Data is synthetic and every
fetch the rows depend on is mocked (#510).

The docked bar centres its title and controls on its own middle line (#1580),
and its icon and title keep the Code header's size and type (#1295), light and
dark, for a normal session and the chief.
"""
from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.waits import stable_read
from tests.e2e.session._bar_vs_header import (
    assert_bar_matches_head,
    bar_boxes,
    head_boxes,
)

pytestmark = pytest.mark.smoke

RAIL = 80
_A = "sid-wide-a-1135"
_B = "sid-wide-b-1135"


def _row_data(sid: str, title: str, *, label: str = "") -> dict:
    return {
        "session_id": sid, "kind": "remote", "agent": "copilot",
        "project_dir": "E:/stubfolder/wideproj", "name": "wideproj",
        "alive": True, "started_at": 1_790_150_400.0,
        "live_title": "", "prompt_title": "", "manual_title": title,
        **({"label": label} if label else {}),
    }


def _mock(page: Page) -> None:
    def fulfill(body):
        return lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(body)
        )

    page.route(re.compile(r".*/api/claude-code/git-status$"), fulfill({"projects": []}))
    page.route(
        re.compile(r".*/api/claude-code/sessions$"),
        fulfill({"sessions": [
            _row_data(_A, "Wide demo A"), _row_data(_B, "Wide demo B", label="chief"),
        ]}),
    )
    page.route(
        re.compile(r".*/api/claude-code/sessions/[^/]+/transcript(\?.*)?$"),
        fulfill({
            "available": True, "source": "native", "reason": None,
            "entries": [], "next_cursor": None, "session_id": _A,
        }),
    )


def _row(page: Page, sid: str):
    return page.locator(f'#sessionsList li.session-item[data-session-id="{sid}"]')


def _box(page: Page, selector: str) -> dict:
    box = stable_read(lambda: page.locator(selector).bounding_box())
    assert box, f"{selector} has no layout box"
    return box


def _fixed_width(page: Page) -> float:
    """The width a `position: fixed; inset: 0` layer gets — the viewport less
    the page's reserved scrollbar gutter, which `clientWidth` does not report."""
    return page.evaluate(
        """() => {
          const probe = document.createElement('div');
          probe.style.cssText = 'position:fixed;left:0;right:0;top:0;height:1px';
          document.body.appendChild(probe);
          const width = probe.getBoundingClientRect().width;
          probe.remove();
          return width;
        }"""
    )


_OFF_CENTRE = """
() => {
  const bar = document.querySelector('#terminalOverlay .terminal-bar').getBoundingClientRect();
  const mid = (r) => r.top + r.height / 2;
  return ['#terminalBack', '#terminalTitle', '#contextRing', '#sessionMode', '#terminalMenu']
    .map((sel) => [sel, mid(document.querySelector(sel).getBoundingClientRect()) - mid(bar)])
    .filter(([, off]) => Math.abs(off) > 1);
}
"""


def _assert_bar_is_centred_with_the_header_type(page: Page, *, chief: bool) -> None:
    """#1580: everything in the docked bar sits on the bar's middle line.
    #1295: the title keeps the list header's sizes and type."""
    original = page.evaluate("() => document.documentElement.dataset.theme || ''")
    try:
        for theme in ("light", "dark"):
            page.evaluate("(t) => { document.documentElement.dataset.theme = t; }", theme)
            off = stable_read(lambda: page.evaluate(_OFF_CENTRE))
            assert not off, f"{theme}: off the bar's middle line: {off}"
            assert_bar_matches_head(
                head_boxes(page), bar_boxes(page), docked=True, chief=chief,
                where=f"{theme} {'chief' if chief else 'session'}",
            )
    finally:
        page.evaluate("(t) => { document.documentElement.dataset.theme = t; }", original)


def _skip_unless_desktop(browser_name: str) -> None:
    if browser_name != "chromium":
        pytest.skip("fine-pointer layout; the WebKit projection is an iPhone")


def test_session_opens_beside_the_list_switching_keeps_it_open_and_below_1100px_it_covers(
    authed_page: Page, base_url: str, browser_name: str
) -> None:
    _skip_unless_desktop(browser_name)
    page = authed_page
    page.set_viewport_size({"width": 1440, "height": 900})
    _mock(page)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    overlay = page.locator("#terminalOverlay")
    empty = page.locator("#sessionDetailEmpty")

    # Nothing open: the detail pane says so, beside the list.
    expect(_row(page, _A)).to_be_visible()
    expect(empty).to_be_visible()
    width = _fixed_width(page)
    list_box = _box(page, ".app")
    detail_left = RAIL + (width - RAIL) / 2.5
    assert abs(list_box["x"] - RAIL) <= 1, f"list pane starts at {list_box['x']}"
    assert abs(list_box["x"] + list_box["width"] - detail_left) <= 1, list_box
    assert abs(_box(page, "#sessionDetailEmpty")["x"] - detail_left) <= 1

    # Open A: the view docks into the detail pane and the list stays usable.
    _row(page, _A).locator(".session-open").click()
    expect(overlay).to_be_visible()
    expect(empty).to_be_hidden()
    view = _box(page, "#terminalOverlay")
    assert abs(view["x"] - detail_left) <= 1, f"view starts at {view['x']}, not {detail_left}"
    assert abs(view["x"] + view["width"] - width) <= 1, "view must reach the window's edge"
    expect(page.locator("nav.tabs")).to_be_visible()
    expect(_row(page, _A)).to_have_attribute("aria-current", "true")
    expect(page.locator("#terminalTitle")).to_contain_text("Wide demo A")
    expect(page.locator("#terminalTitle .terminal-title-icon")).to_have_count(1)
    _assert_bar_is_centred_with_the_header_type(page, chief=False)

    # Switching sessions replaces the view in place; it never closes.
    _row(page, _B).locator(".session-open").click()
    expect(overlay).to_be_visible()
    expect(page.locator("#terminalTitle")).to_contain_text("Wide demo B")
    expect(page.locator("#terminalTitle .terminal-title-crown")).to_have_count(1)
    _assert_bar_is_centred_with_the_header_type(page, chief=True)
    expect(_row(page, _B)).to_have_attribute("aria-current", "true")
    expect(_row(page, _A)).not_to_have_attribute("aria-current", "true")

    # Leaving the Code tab closes the view; coming back shows the empty pane.
    page.locator("#tabBoard").click()
    expect(overlay).to_be_hidden()
    expect(empty).to_be_hidden()
    page.locator("#tabClaude").click()
    expect(empty).to_be_visible()
    expect(_row(page, _B)).not_to_have_attribute("aria-current", "true")

    # Below the wide breakpoint the view still covers the whole window.
    page.set_viewport_size({"width": 1099, "height": 800})
    page.reload(wait_until="domcontentloaded")
    expect(empty).to_be_hidden()
    _row(page, _A).locator(".session-open").click()
    expect(overlay).to_be_visible()
    view = _box(page, "#terminalOverlay")
    width = _fixed_width(page)
    assert view["x"] == 0 and view["width"] == width, f"view no longer covers: {view}"
