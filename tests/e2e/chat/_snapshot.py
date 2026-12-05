"""⋮ Download snapshot, end to end in the browser.

Called by a Chat test that already has the overlay open on a scripted
transcript, so it costs no collected node of its own. It pins what the file
holds (every page of messages, a long reply in full, no tool call or output),
that it matches the chat bubble the app drew, and that it opens from disk with
no script and no request, its Chat / Terminal switch and its light and dark
tokens working there.
"""

from __future__ import annotations

import json as _json
import re
import tempfile
from pathlib import Path

from playwright.sync_api import Page, expect

_FULL = "the capped reply, now in full: LAST-WORDS"
_LOOK_JS = """el => { const s = getComputedStyle(el);
  return [s.backgroundColor, s.borderTopColor, s.borderTopLeftRadius, s.color, s.fontSize]; }"""


def _stub(page: Page, sid: str, newest: dict, older: dict) -> None:
    capped = {"kind": "assistant", "timestamp": "2026-09-14T09:00:09Z", "text": "the capped reply",
              "truncated": True, "sidechain": False, "offset": 4000}
    doorbell = {"kind": "user", "timestamp": "2026-09-14T09:00:30Z", "text": "doorbell line",
                "truncated": False, "sidechain": False, "auto": "doorbell"}
    older = {**older, "entries": older["entries"] + [capped, doorbell]}

    def _page(route):
        url = route.request.url
        if "after=" in url:
            body = {"available": True, "changed": False, "reset": False, "entries": [], "pending": [],
                    "tail": 0, "size": 1}
        else:
            body = older if "before=" in url else newest
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(body))

    base = r".*/api/claude-code/sessions/" + sid + r"/transcript"
    page.route(re.compile(base + r"(\?.*)?$"), _page)
    page.route(re.compile(base + r"/entry\?.*"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=_json.dumps({"available": True, "text": _FULL, "truncated": False}),
    ))


def _menu(page: Page, name: str) -> None:
    page.locator("#terminalMenu").click()
    page.locator(".terminal-menu").get_by_role("menuitem", name=name).click()


def check_snapshot_download(page: Page, sid: str, newest: dict, older: dict) -> None:
    _stub(page, sid, newest, older)
    app_look = page.locator("#transcriptList .tr-bubble:not(summary)").first.evaluate(_LOOK_JS)

    _menu(page, "Hide automatic: doorbell, hook-hold and compact-summary turns")
    _menu(page, "Download snapshot")
    sheet = page.locator("#confirmDialog")
    expect(sheet).to_be_visible()
    expect(sheet).to_contain_text("Snapshot ready")
    with page.expect_download() as caught:
        sheet.get_by_role("button", name="Save file").click()
    expect(sheet).to_be_hidden()
    _menu(page, "Show automatic: doorbell, hook-hold and compact-summary turns")
    name = caught.value.suggested_filename
    assert re.fullmatch(r"transcriptproj-Transcript-demo-\d{8}-\d{4}\.html", name), name

    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / name
        caught.value.save_as(saved)
        html = saved.read_text(encoding="utf-8")
        for kept in ("older prompt", "older reply", "Please fix the flaky test", "Fixed it.", "LAST-WORDS"):
            assert kept in html, kept
        for left_out in ("3 passed in 1.2s", "def stable_read", "system-reminder",
                         "Let me look at conftest", "test_git_status_flags"):
            assert left_out not in html, left_out
        assert "<script" not in html and "default-src 'none'" in html
        _check_opened(page, saved, sid, app_look)


def _check_opened(page: Page, saved: Path, sid: str, app_look: list) -> None:
    doc = page.context.new_page()
    try:
        requests: list = []
        doc.on("request", lambda request: requests.append(request.url))
        doc.set_viewport_size(page.viewport_size or {"width": 1280, "height": 900})
        doc.emulate_media(color_scheme="light")
        doc.goto(saved.as_uri(), wait_until="load")

        expect(doc.locator(".snap-head h1")).to_have_text("Transcript demo")
        expect(doc.locator(".snap-repo")).to_have_text("transcriptproj")
        # The app's nav fade is a fixed pseudo-element on <body>: copied into
        # the file it would lie over the text at the bottom of the screen.
        fades = doc.evaluate(
            "() => ['::before', '::after'].map(p => getComputedStyle(document.body, p).content)")
        assert fades == ["none", "none"], fades
        link = doc.get_by_role("link", name="Open the session in App Launcher Lite")
        expect(link).to_have_attribute("href", re.compile(r"/\?session=" + sid + "$"))

        chat, term = doc.locator(".chat-pane"), doc.locator(".snap-term")
        expect(chat).to_be_visible()
        expect(term).to_be_hidden()
        assert chat.locator(".tr-bubble:not(summary)").last.evaluate(_LOOK_JS) == app_look
        # Hide automatic was on: the turn nobody typed stays folded until opened.
        folded = chat.get_by_text("doorbell line").last
        expect(folded).to_be_hidden()
        chat.locator(".snap-auto summary").get_by_text("1 automatic turn").click()
        expect(folded).to_be_visible()
        light = doc.locator("body").evaluate("el => getComputedStyle(el).backgroundColor")
        doc.emulate_media(color_scheme="dark")
        dark = doc.locator("body").evaluate("el => getComputedStyle(el).backgroundColor")
        assert light != dark, (light, dark)

        doc.locator(".snap-switch").get_by_text("Terminal").click()
        expect(term).to_be_visible()
        expect(chat).to_be_hidden()
        expect(term).to_contain_text("**shared budget**")
        expect(term).to_contain_text("older prompt")

        overflow = doc.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 0, f"the saved file scrolls sideways by {overflow}px"
        assert all(url.startswith("file:") for url in requests), requests
    finally:
        doc.close()
