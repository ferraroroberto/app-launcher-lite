"""Holding the dictation mic picks the microphone for one take; a tap never does.

Browser leg of the picker (``shared/voice-mic-picker.js``). Chromium's fake
microphone feeds the real recorder, so a take really records; ``enumerateDevices``
is stubbed to list named inputs and ``getUserMedia`` is wrapped to record each
constraint it is asked for and to refuse an input that left the list, the way a
browser refuses an unplugged headset. The gate's browsers have no real second
input, so these pins prove the constraint, the menu and the fallbacks, not a
Bluetooth headset.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface

# Chromium only: WebKit has no fake microphone.
pytestmark = [pytest.mark.smoke, pytest.mark.unbundled]

_STUBS = """
(() => {
  window.__gum = [];
  window.__devices = %s;
  const md = navigator.mediaDevices;
  const real = md.getUserMedia.bind(md);
  md.enumerateDevices = async () => window.__devices;
  md.getUserMedia = async (constraints) => {
    window.__gum.push(constraints);
    const exact = constraints && constraints.audio && constraints.audio.deviceId
      && constraints.audio.deviceId.exact;
    if (exact && !window.__devices.some((d) => d.deviceId === exact)) {
      const e = new Error('gone'); e.name = 'OverconstrainedError'; throw e;
    }
    return real({ audio: true });
  };
})()
"""

# Mounts one dictation on a throwaway button, importing voice.js from the URL
# the app itself loaded so the module and its state are shared.
_MOUNT = """async () => {
  const hit = performance.getEntriesByType('resource').find(e => /\\/voice\\.js/.test(e.name));
  const mod = await import(hit ? hit.name : '/static/voice/voice.js');
  const button = document.createElement('button');
  button.id = 'e2eMic';
  // The app's mics are icon buttons; a bare one draws the browser's own fill.
  button.className = 'icon-button';
  button.textContent = 'mic';
  button.style.cssText = 'position:fixed;z-index:9999;left:40px;bottom:200px;min-width:80px;min-height:48px';
  const field = document.createElement('textarea');
  document.body.append(button, field);
  window.__dictation = mod.createDictation({ button, getTextarea: () => field });
  // The composer wires its own click the same way.
  button.addEventListener('click', () => window.__dictation.toggle());
}"""

_TWO = [
    {"kind": "audioinput", "deviceId": "default", "label": "Default - Headset", "groupId": "g1"},
    {"kind": "audioinput", "deviceId": "id-headset", "label": "Headset", "groupId": "g1"},
    {"kind": "audioinput", "deviceId": "id-builtin", "label": "Built-in microphone", "groupId": "g2"},
]

_EXACT = {"audio": {"deviceId": {"exact": "id-builtin"}}}


def _hold(page: Page) -> None:
    page.locator("#e2eMic").hover()
    page.mouse.down()


def _stop(page: Page, mic) -> None:
    mic.click()
    expect(mic).not_to_have_class(re.compile(r"\brecording\b"))
    page.wait_for_function("() => !window.__dictation.isBusy()")


def test_holding_the_mic_picks_the_microphone_for_that_take_only(authed_page: Page, base_url: str) -> None:
    """Tap = default, hold = menu, a pick lasts one take, and every refusal still records."""
    page = authed_page
    lines: list[str] = []
    page.on("console", lambda m: lines.append(m.text) if m.type == "info" else None)
    page.add_init_script(_STUBS % json.dumps(_TWO))
    # No speech backend is set up: each stopped take is simply accepted.
    page.route("**/api/transcribe/sessions", lambda route: route.fulfill(status=503, body="nope"))
    page.route(
        "**/api/transcribe",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"transcript": "", "silent": true}'
        ),
    )
    page.goto(base_url, wait_until="domcontentloaded")
    page.evaluate(_MOUNT)
    mic = page.locator("#e2eMic")
    menu = page.locator('[data-surface="terminal.mic-menu"]')
    rec = re.compile(r"\brecording\b")

    mic.click()  # a tap: the default input, no picker
    expect(mic).to_have_class(rec)
    expect(menu).to_have_count(0)
    _stop(page, mic)

    _hold(page)
    expect(menu).to_be_visible()
    items = menu.locator(".row-menu-item")
    assert items.all_inner_texts() == ["Headset (default)", "Built-in microphone"]
    # The last take's toast fades on its own clock: the capture must not race it.
    page.evaluate("() => document.getElementById('toast')?.remove()")
    surface(page, "terminal.mic-menu")
    page.mouse.up()  # the click that ends a hold is not a tap
    expect(menu).to_be_visible()
    assert len(page.evaluate("window.__gum")) == 1
    items.nth(1).click()
    expect(mic).to_have_class(rec)
    _stop(page, mic)

    mic.click()  # the next tap is back on the default
    expect(mic).to_have_class(rec)
    _stop(page, mic)

    _hold(page)  # unplugged between the pick and the grant: the default, with a toast
    expect(menu).to_be_visible()
    page.mouse.up()
    page.evaluate("window.__devices = window.__devices.filter((d) => d.deviceId !== 'id-builtin')")
    menu.locator(".row-menu-item").nth(1).click()
    expect(page.locator("#toast")).to_contain_text("recording from the default one")
    expect(mic).to_have_class(rec)
    _stop(page, mic)

    _hold(page)  # one microphone left: nothing to choose, so the hold records at once
    expect(mic).to_have_class(rec)
    page.mouse.up()
    expect(menu).to_have_count(0)
    _stop(page, mic)  # the hold's own click did not stop the take; this tap does

    assert page.evaluate("window.__gum") == [
        {"audio": True}, _EXACT, {"audio": True}, _EXACT, {"audio": True}, {"audio": True},
    ]
    sources = [t for t in lines if "[dictation] source:" in t]
    assert [t.rsplit(" ", 1)[1] for t in sources] == [
        "(default)", "(picked)", "(default)", "(default)", "(default)",
    ], sources
