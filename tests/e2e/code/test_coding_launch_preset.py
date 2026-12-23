"""Coding tab: the launch-preset dropdown and what a project launch sends.

A saved preset whose model is on the Copilot list gets a dropdown first on the
Projects launch toolbar (nothing is drawn without one). Picking a preset makes
the next launch carry its model, effort and context; Default sends none of them.
A preset whose model is off the list is not offered, so with only that one saved
no dropdown is drawn. At phone width the toolbar is two aligned rows at one type
size, whichever preset is picked.
"""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_PHONE = {"width": 390, "height": 844}

_PRESETS = [
    {"id": "p-high", "name": "MAI Flash high", "agent": "copilot", "model": "mai-code-2-flash", "effort": "high"},
    {"id": "p-long", "name": "Luna long", "agent": "copilot", "model": "gpt-6-luna", "effort": "xhigh",
     "context": "long_context"},
    # Its model is not on the list below, so the server would refuse it: not offered.
    {"id": "p-gone", "name": "Unlisted", "agent": "copilot", "model": "not-listed", "effort": "high"},
]
_AGENTS = [{"id": "copilot", "label": "GitHub Copilot CLI", "available": True, "fullscreen": False}]
_ROW = {"id": "alpha", "name": "alpha", "kind": "claude-code", "forge": "gitlab", "project_dir": "E:/stubfolder/alpha",
        "added_at": "", "is_favorite": False, "repo_url": None, "issues_url": None}


def _install_routes(page: Page, presets: list, launches: list) -> None:
    def _config(route):
        body = route.fetch().json()
        body["launch_presets"] = presets
        body["copilot"]["models_available"] = ["gpt-6-luna", "mai-code-2-flash"]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    def _launch(route):
        launches.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(status=500, content_type="application/json", body=json.dumps({"detail": "stub"}))

    # Availability comes from the host's PATH, so stub it: the launch button is
    # disabled on a machine with no Copilot CLI (the Mac runner).
    page.route("**/api/agents", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"agents": _AGENTS, "vscode_available": False})))
    page.route("**/api/config", _config)
    page.route("**/api/apps", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"scan_root": "E:/stubfolder", "apps": [_ROW]})))
    page.route("**/api/apps/alpha/launch", _launch)


_MEASURE_JS = """() => {
  const q = (s) => {
    const e = document.querySelector(s);
    const r = e.getBoundingClientRect();
    return { fs: getComputedStyle(e).fontSize, x: r.x, y: r.y, w: r.width, h: r.height, right: r.right };
  };
  return {
    picker: q('#codingPresetBtn'),
    sync: q('#gitSyncAllBtn'),
    refresh: q('#gitRefreshBtn'),
    detached: q('label.launch-switch:has(#claudeDetached) .launch-switch-label'),
    resume: q('label.launch-switch:has(#claudeResume) .launch-switch-label'),
    detachedSwitch: q('#claudeDetached'),
    resumeSwitch: q('#claudeResume'),
    docWidth: document.documentElement.scrollWidth,
  };
}"""


def _assert_toolbar_rows(page: Page) -> None:
    """The picker, Sync all and Refresh share the top row; the switches share the row below."""
    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme)
        page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
        m = page.evaluate(_MEASURE_JS)
        sizes = {n: m[n]["fs"] for n in ("picker", "sync", "refresh", "detached", "resume")}
        assert len(set(sizes.values())) == 1, f"{theme}: one type size across the toolbar, got {sizes}"
        top = [m["picker"], m["sync"], m["refresh"]]
        assert max(c["y"] for c in top) - min(c["y"] for c in top) < 1, f"{theme}: top row not aligned: {top}"
        assert len({round(c["h"]) for c in top}) == 1, f"{theme}: top row heights differ: {top}"
        assert m["picker"]["right"] < m["sync"]["x"] and m["sync"]["right"] < m["refresh"]["x"]
        # A download glyph alone names nothing a reader knows, so it says what it does.
        assert page.locator("#gitSyncAllBtn").inner_text().strip() == "Sync all"
        assert abs(m["detachedSwitch"]["y"] - m["resumeSwitch"]["y"]) < 1, f"{theme}: switches on two lines"
        assert m["detachedSwitch"]["y"] > m["picker"]["y"] + m["picker"]["h"]
        assert abs(m["detached"]["x"] - m["picker"]["x"]) < 1, f"{theme}: switches not flush with the picker"
        assert m["docWidth"] <= _PHONE["width"], f"{theme}: page wider than the phone: {m['docWidth']}"


def _launch_alpha(page: Page, launches: list) -> dict:
    before = len(launches)
    page.locator('.coding-item[data-id="alpha"] .action-row-main').click()
    for _ in range(50):
        if len(launches) > before:
            return launches[-1]
        page.wait_for_timeout(100)
    raise AssertionError("the project row's launch never posted")


def test_a_picked_preset_sets_the_launch_model_effort_and_context(
    authed_page: Page, base_url: str
) -> None:
    launches: list = []
    authed_page.set_viewport_size(_PHONE)
    _install_routes(authed_page, _PRESETS, launches)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.locator("details.projects-card").evaluate("el => { el.open = true; }")
    expect(authed_page.locator("#claudeList .coding-item")).to_have_count(1)

    combo = authed_page.locator("#codingPresetCombo")
    trigger = authed_page.locator("#codingPresetBtn")
    expect(trigger).to_have_text("Default")
    assert "model" not in _launch_alpha(authed_page, launches)

    trigger.click()
    options = authed_page.locator("#codingPresetMenu [role=option]")
    expect(options).to_have_text(["Default", "MAI Flash high · high", "Luna long · xhigh · long_context"])
    expect(authed_page.locator('[data-surface="code.preset-menu"]')).to_be_visible()
    surface(authed_page, "code.preset-menu")

    options.nth(1).click()
    expect(combo).to_have_attribute("data-value", "p-high")
    sent = _launch_alpha(authed_page, launches)
    assert (sent["model"], sent["effort"]) == ("copilot:mai-code-2-flash", "high")
    assert "context" not in sent

    trigger.click()
    authed_page.locator("#codingPresetMenu [role=option]").nth(2).click()
    sent = _launch_alpha(authed_page, launches)
    assert (sent["model"], sent["effort"], sent["context"]) == ("copilot:gpt-6-luna", "xhigh", "long_context")
    # The longest label the picker carries is on show: the layout holds with it.
    _assert_toolbar_rows(authed_page)

    trigger.click()
    authed_page.locator("#codingPresetMenu [role=option]").nth(0).click()
    sent = _launch_alpha(authed_page, launches)
    assert not {"model", "effort", "context"} & set(sent)

    # Only a preset whose model is off the list is saved: nothing is drawn. The
    # routes installed last answer first.
    _install_routes(authed_page, [_PRESETS[2]], [])
    authed_page.reload(wait_until="domcontentloaded")
    authed_page.locator("details.projects-card").evaluate("el => { el.open = true; }")
    expect(authed_page.locator("#claudeList .coding-item")).to_have_count(1)
    expect(authed_page.locator("#codingPresetCombo")).to_have_count(0)
