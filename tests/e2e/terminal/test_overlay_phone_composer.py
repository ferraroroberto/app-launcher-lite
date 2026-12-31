"""The session overlay keeps its composer and its bar on-screen on a phone.

Opening the overlay pins ``body`` (``lockBodyScroll()``, the plain pin the
vendored nav asks of an app that pins its body). The nav's
``html { min-height: calc(100dvh + 1px) }`` keeps the document scrollable
while the body is out of flow, so iOS never contracts the layout viewport and
leaves a dead band under the composer (#1099). This pins, at three phone
geometries and in both modes, that the body is pinned, the document still has
scrollable range, and all four composer buttons are on-screen and
hit-testable, and that the overlay refuses to chain a scroll to the document.

``env(safe-area-inset-bottom)`` is ``0px`` here and no engine reproduces iOS's
viewport contraction, so a green run does **not** prove the band is gone: that
is a device reading. Chromium gets touch emulation so the phone rules
(``pointer: coarse``) apply.

The same test then sweeps the overlay's top bar, one page load per leg on the
same page and PTY, each leg a former test kept as a named helper:

* the model pill (#1383), formerly ``test_terminal_model_pill.py``: left of the
  context ring and level with it, absent (not blank) with no model, and at
  360px the title sits on its own line while the bar does not overflow;
* a long title (#1184): one ellipsized line in a row as tall as the page
  header's, and the layout lint finds nothing in the bar;
* the title's icon and words (#1295): where the Coding tab header's icon and
  title were, same size and type, light and dark, normal session and chief, in
  Terminal and in Chat (``_bar_vs_header.py``);
* the model chip of a Copilot session opens Switch model, and a pick
  changes the chip only on the server's confirmation;
* the bar's row fit (#514, #981), formerly ``test_terminal_bar_overflow.py``:
  every control inside the viewport with no scroller, at 320px and at the
  projection's default width. iPhone only, where that width reproduces.

Last, the terminal follows its box (``_refit_legs.py``): the mirror window,
then a terminal first opened under a phone keyboard, at phone and desktop widths.
Then a PC browser joins the phone's session and the two take the terminal in
turn (``_two_sizers_leg.py``).

The bar legs stub the context ring's route with a number (a stub-child PTY
paints no statusline, and the ring only draws with one) and the sessions
list's ``model`` field (the derivation is pinned by
``tests/unit/sessions/test_session_model.py``), so they measure the worst
case: ring, toggle, 🔊 and ⋮ all showing.
"""

from __future__ import annotations

import json
import re
from typing import Optional

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e._layout_lint import lint_layout
from tests.e2e.fixtures.env import autoboot_enabled
from tests.e2e.fixtures.routes import fulfill_edited_json
from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS, wait_until
from tests.e2e.session._bar_vs_header import (
    assert_bar_matches_head,
    bar_boxes,
    head_boxes,
)
from tests.e2e.terminal._refit_legs import (
    leg_mirror_keeps_the_last_row_above_its_composer,
    leg_terminal_follows_its_box,
)
from tests.e2e.terminal._two_sizers_leg import (
    leg_phone_terminal_survives_a_pc_browser_joining,
)

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

# Phone portraits: iPhone 15 Pro Max (the WebKit projection's own), a
# 6.1" iPhone, and the SE — the narrowest composer the fleet still targets.
_GEOMETRIES = [(430, 932), (390, 844), (375, 667)]
_BUTTONS = ("composer-mic", "composer-keys", "composer-image", "composer-send")

# Longer than any one-line title on a phone, within the 60 a rename allows.
_LONG_TITLE = "Rewrite the summer vegetable bed watering schedule summaries"

# The model pill's narrow phone, and the bar's narrowest one (iPhone SE 1st-gen).
_PILL_PHONE = {"width": 360, "height": 740}
_NARROW_VIEWPORT = {"width": 320, "height": 640}

_MEASURE = """
(mount) => {
  const vh = window.innerHeight, vw = window.innerWidth;
  const buttons = ['composer-mic', 'composer-keys', 'composer-image', 'composer-send']
    .map((cls) => {
      const b = document.querySelector('#' + mount + ' .' + cls);
      const r = b.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return {
        cls,
        top: r.top, bottom: r.bottom, left: r.left, right: r.right,
        width: r.width, height: r.height,
        hittable: !!hit && (hit === b || b.contains(hit)),
      };
    });
  const se = document.scrollingElement;
  return {
    vh, vw, buttons,
    scrollRange: se.scrollHeight - se.clientHeight,
    bodyPosition: getComputedStyle(document.body).position,
  };
}
"""


class _BarStubs:
    """The context ring's percentage and every session's ``model``, switched per leg."""

    def __init__(self, page: Page) -> None:
        self.percent: Optional[int] = 42
        self.stale = False
        self.estimated = False
        self.model: Optional[str] = None
        self.agent: Optional[str] = None
        self.credits: Optional[float] = None
        self.switch: Optional[dict] = None
        self.title: Optional[str] = None
        self.label: Optional[str] = None
        # The (model, switch) the last sessions read was answered with.
        self.served: Optional[tuple] = None
        page.route(re.compile(r".*/api/claude-code/sessions/[^/]+/context$"), self._context)
        page.route(re.compile(r".*/api/claude-code/sessions$"), self._sessions)

    def _context(self, route) -> None:
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"available": True, "percent": self.percent,
                             "percent_stale": self.stale, "percent_estimated": self.estimated,
                             "ai_credits": self.credits,
                             "reason": None if self.percent is not None else "compacted"}),
        )

    def _sessions(self, route) -> None:
        def edit(body: dict) -> None:
            for sess in body.get("sessions", []):
                sess["model"] = self.model
                sess["model_switch"] = self.switch
                if self.agent:
                    sess["agent"] = self.agent
                if self.title:
                    sess["manual_title"] = self.title
                if self.label:
                    sess["label"] = self.label
            self.served = (self.model, self.switch)

        fulfill_edited_json(route, edit)


def _open_by_row(page: Page, base_url: str, sid: str) -> None:
    # The session-list row tap is the phone path: the ?terminal= deep link
    # would classify this loopback open as a PC mirror window (#241), not the
    # phone overlay this test measures.
    page.goto(base_url, wait_until="domcontentloaded")
    # The row's left padding: a tap on a shortened name shows it whole instead of opening.
    page.locator(
        f'#sessionsList li.session-item[data-session-id="{sid}"] .session-open'
    ).click(position={"x": 4, "y": 4})
    page.wait_for_selector("#terminalOverlay:not([hidden])", timeout=OVERLAY_OPEN_MS)


def _check_mode(page: Page, mode: str, geometry: tuple) -> None:
    mount = "chatComposeBar" if mode == "chat" else "terminalComposeBar"
    seg = "#sessionModeChat" if mode == "chat" else "#sessionModeTerminal"
    page.locator(seg).click()
    expect(page.locator("#terminalOverlay")).to_have_attribute("data-mode", mode)
    # The loopback harness can hide a mount or the mic (no voice backend);
    # un-hide both so the full 2x2 grid is what gets measured.
    page.evaluate(
        """(mount) => {
          const host = document.getElementById(mount);
          host.hidden = false;
          host.querySelectorAll('.compose-tools button').forEach((b) => {
            b.hidden = false; b.style.display = '';
          });
        }""",
        mount,
    )
    expect(page.locator(f"#{mount} .compose-bar")).to_be_visible()
    m = page.evaluate(_MEASURE, mount)
    where = f"{mode} @ {geometry[0]}x{geometry[1]}"

    assert m["bodyPosition"] == "fixed", (
        f"{where}: body is not pinned behind the overlay (got {m['bodyPosition']})."
    )
    assert m["scrollRange"] >= 1, (
        f"{where}: the document has no scrollable overflow with the body pinned "
        f"(range {m['scrollRange']}px); the nav's html min-height must hold "
        "(#1099)."
    )
    for b in m["buttons"]:
        assert b["width"] >= 40 and b["height"] >= 40, f"{where}: {b} collapsed"
        assert b["top"] >= 0 and b["bottom"] <= m["vh"] + 0.5, (
            f"{where}: {b['cls']} is off-screen vertically: {b} (viewport {m['vh']})"
        )
        assert b["left"] >= 0 and b["right"] <= m["vw"] + 0.5, (
            f"{where}: {b['cls']} is off-screen horizontally: {b}"
        )
        assert b["hittable"], f"{where}: {b['cls']} is covered at its center: {b}"


def _check_no_scroll_chaining(page: Page, browser_name: str) -> None:
    # No background scroll. The document stays 1px scrollable by design, so
    # what keeps a gesture from reaching it is the overlay refusing to chain
    # (overflow hidden + overscroll-behavior contain). Pinned structurally
    # on both engines...
    guards = page.evaluate(
        """() => {
          const o = getComputedStyle(document.getElementById('terminalOverlay'));
          // Playwright's Windows WebKit build has no overscroll-behavior at
          // all (iOS Safari 16+ does); there the declaration is unreadable,
          // not absent, so only engines that implement it are asserted on.
          const supported = CSS.supports('overscroll-behavior', 'contain');
          return { overflow: o.overflowY, position: o.position,
                   overscroll: supported ? o.getPropertyValue('overscroll-behavior-y') : 'contain' };
        }"""
    )
    assert guards == {"overflow": "hidden", "overscroll": "contain", "position": "fixed"}, (
        f"the overlay no longer stops scroll chaining to the document: {guards}"
    )
    if browser_name == "webkit":
        return  # ...and behaviourally where the engine can wheel (mobile WebKit can't).
    page.evaluate("() => window.scrollTo(0, 0)")
    box = page.locator("#terminalOverlay .terminal-bar").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.wheel(0, 400)
    page.wait_for_timeout(300)
    assert page.evaluate("() => window.scrollY") == 0, (
        "a wheel over the overlay scrolled the document behind it"
    )


def _leg_model_pill_sits_left_of_the_ring_and_the_header_still_fits(
    page: Page, base_url: str, sid: str, stubs: _BarStubs
) -> None:
    """#1383: a neutral pill left of the context ring names the session's model."""
    page.set_viewport_size(_PILL_PHONE)
    stubs.model, stubs.percent = "Opus", 42
    _open_by_row(page, base_url, sid)

    pill = page.locator("#terminalModel")
    ring = page.locator("#contextRing")
    expect(pill).to_be_visible()
    expect(pill).to_have_text("Opus")
    expect(ring).to_be_visible()
    # Every control showing, at a current iPhone's width: the pill reads in full.
    page.set_viewport_size({"width": 390, "height": 740})
    wide = page.evaluate(
        "() => { const p = document.querySelector('#terminalModelLabel');"
        " return p.scrollWidth > p.clientWidth; }"
    )
    assert not wide, "the model pill clips its own text at 390px"
    # Then the narrow phone: the bar must still not overflow.
    page.set_viewport_size(_PILL_PHONE)

    order = page.eval_on_selector_all(
        "#terminalOverlay .terminal-bar-actions > *", "els => els.map(el => el.id)"
    )
    assert order[:2] == ["terminalModel", "contextRing"], order

    geo = page.evaluate(
        """() => {
          const r = (s) => document.querySelector(s).getBoundingClientRect();
          const bar = document.querySelector('#terminalOverlay .terminal-bar');
          const group = document.querySelector('#terminalOverlay .terminal-bar-actions');
          return {
            vw: window.innerWidth,
            pill: r('#terminalModel'), ring: r('#contextRing'),
            title: r('#terminalTitle'), menu: r('#terminalMenu'),
            back: r('#terminalBack'),
            barScroll: bar.scrollWidth, barClient: bar.clientWidth,
            groupScroll: group.scrollWidth, groupClient: group.clientWidth,
          };
        }"""
    )
    assert geo["pill"]["right"] <= geo["ring"]["left"], "the pill is not left of the ring"
    assert abs(
        (geo["pill"]["top"] + geo["pill"]["bottom"]) / 2
        - (geo["ring"]["top"] + geo["ring"]["bottom"]) / 2
    ) <= 2, "the pill is not level with the ring"
    # No overflow at 360px: the bar, the group and the right-most control.
    assert geo["barScroll"] <= geo["barClient"] + 1, geo
    assert geo["groupScroll"] <= geo["groupClient"] + 1, geo
    assert geo["menu"]["right"] <= geo["vw"], f"⋮ pushed off-screen: {geo['menu']}"
    assert geo["back"]["left"] >= 0
    # The title has its own line above the controls, which stay on one line.
    assert geo["title"]["bottom"] <= geo["back"]["top"] + 1, geo
    assert abs(geo["back"]["top"] - geo["menu"]["top"]) <= 2, geo


def _leg_long_title_is_one_line_and_the_bar_lints_clean(
    page: Page, base_url: str, sid: str, stubs: _BarStubs
) -> None:
    """#1184: a long title is one ellipsized line in a row as tall as the page
    header's, with the desktop bar's side padding, and the layout lint (clipped
    text, 44px targets, overlap, spill) finds nothing in the bar, light and dark,
    with the model chip and the credits label both showing."""
    # Top excluded: the phone's title row is flush with the top, as the Coding
    # header's is (#1295).
    bar_padding = (
        "el => { const s = getComputedStyle(el);"
        " return [s.paddingLeft, s.paddingRight, s.paddingBottom].join(' '); }"
    )
    bar = page.locator("#terminalOverlay .terminal-bar")
    page.set_viewport_size({"width": 1280, "height": 800})
    _open_by_row(page, base_url, sid)
    desktop_padding = bar.evaluate(bar_padding)
    page.set_viewport_size({"width": 390, "height": 844})
    stubs.model, stubs.percent, stubs.credits = "gpt-5.6-luna", 42, 5.62
    stubs.agent, stubs.title = "copilot", _LONG_TITLE
    try:
        _open_by_row(page, base_url, sid)
        title = page.locator("#terminalTitle")
        expect(title).to_have_text(_LONG_TITLE)
        expect(page.locator("#terminalModel")).to_be_visible()
        expect(page.locator("#contextRingLabel")).to_be_visible()
        for theme in ("light", "dark"):
            page.evaluate("(t) => { document.documentElement.dataset.theme = t; }", theme)
            assert bar.evaluate(bar_padding) == desktop_padding, f"{theme}: not the desktop padding"
            height, cut = title.evaluate(
                "el => { const t = el.querySelector('.terminal-title-text');"
                " return [el.getBoundingClientRect().height, t.scrollWidth > t.clientWidth]; }"
            )
            assert cut and abs(height - 52) <= 1, f"{theme}: not one ellipsized line: {height}px"
            in_bar = [
                f.line()
                for f in lint_layout(page)
                # The model chip's label ellipsises by design when space is short.
                if f.kind != "contrast" and "terminalModelLabel" not in f.element
                and page.evaluate(
                    "(s) => !!document.querySelector(s)?.closest('#terminalOverlay .terminal-bar')",
                    f.element,
                )
            ]
            assert in_bar == [], f"{theme}: {in_bar}"
    finally:
        stubs.credits, stubs.agent, stubs.title = None, None, None


def _leg_title_keeps_the_code_headers_icon_and_words(
    page: Page, base_url: str, sid: str, stubs: _BarStubs
) -> None:
    """#1295: opening a session leaves the icon and the title where the Coding
    tab's header had them. On a phone the bar covers the header, so the icon and
    the words share its coordinates (within a pixel), light and dark, for a
    normal session (the coding icon) and the chief (the crown), in Terminal and
    in Chat. The docked desktop layout is pinned in test_wide_code_detail."""
    page.set_viewport_size({"width": 390, "height": 844})
    stubs.title = "Example session title"
    row = f'#sessionsList li.session-item[data-session-id="{sid}"] .session-open'
    try:
        for theme in ("light", "dark"):
            for chief in (False, True):
                stubs.label = "chief" if chief else None
                page.goto(base_url, wait_until="domcontentloaded")
                page.evaluate("(t) => { document.documentElement.dataset.theme = t; }", theme)
                expect(page.locator("#paneClaude .home-head .home-title")).to_be_visible()
                head = head_boxes(page)
                page.locator(row).click()
                page.wait_for_selector("#terminalOverlay:not([hidden])", timeout=OVERLAY_OPEN_MS)
                mark = "terminal-title-crown" if chief else "terminal-title-icon"
                expect(page.locator(f"#terminalTitle .{mark}")).to_have_count(1)
                for mode in ("terminal", "chat"):
                    page.locator(f"#sessionMode{mode.title()}").click()
                    expect(page.locator("#terminalOverlay")).to_have_attribute("data-mode", mode)
                    assert_bar_matches_head(
                        head, bar_boxes(page), chief=chief,
                        where=f"{theme} {'chief' if chief else 'session'}, {mode}",
                    )
    finally:
        stubs.title = stubs.label = None


def _leg_credits_label_and_sheet(
    page: Page, base_url: str, sid: str, stubs: _BarStubs
) -> None:
    """A Copilot session whose footer shows AI credits gets "42% · 5.6 AIC"
    beside the ring, the bar still fits the narrowest phone with the percent
    kept, and the ring's sheet lists context and credits (the footer's own two
    decimals) and says when the percent is an estimate."""
    page.set_viewport_size(_PILL_PHONE)
    stubs.model, stubs.percent, stubs.credits = "gpt-5.6-luna", 42, 5.62
    stubs.agent = "copilot"
    try:
        _open_by_row(page, base_url, sid)
        label = page.locator("#contextRingLabel")
        expect(label).to_have_text("42% · 5.6 AIC")
        # 360px: the unit drops so the percent and the credits both fit.
        assert label.inner_text() == "42% · 5.6"
        geo = page.evaluate(
            """() => {
              const bar = document.querySelector('#terminalOverlay .terminal-bar');
              const menu = document.querySelector('#terminalMenu').getBoundingClientRect();
              return {vw: window.innerWidth, barScroll: bar.scrollWidth,
                      barClient: bar.clientWidth, menuRight: menu.right};
            }"""
        )
        assert geo["barScroll"] <= geo["barClient"] + 1, geo
        assert geo["menuRight"] <= geo["vw"], geo
        # A current iPhone's width has room for the whole label.
        page.set_viewport_size({"width": 390, "height": 740})
        assert label.inner_text() == "42% · 5.6 AIC"
        geo = page.evaluate(
            "() => { const b = document.querySelector('#terminalOverlay .terminal-bar');"
            " return {s: b.scrollWidth, c: b.clientWidth}; }"
        )
        assert geo["s"] <= geo["c"] + 1, geo
        page.set_viewport_size(_PILL_PHONE)
        page.locator("#contextRing").click()
        expect(page.locator("#contextSheet")).to_be_visible()
        expect(page.locator("#contextSheetContext dd")).to_have_text("42%")
        expect(page.locator("#contextSheetCredits dd")).to_have_text("5.62 AIC")
        expect(page.locator("#contextSheetNote")).to_be_hidden()
        page.locator("#contextSheetClose").click()
        expect(page.locator("#contextSheet")).to_be_hidden()
        # A terminal too narrow for the footer's percent: the log's estimate, said so.
        stubs.estimated = True
        _open_by_row(page, base_url, sid)
        expect(page.locator("#contextRing")).to_have_attribute("title", re.compile(", estimated"))
        page.locator("#contextRing").click()
        expect(page.locator("#contextSheetNote")).to_contain_text("too narrow")
        page.locator("#contextSheetClose").click()
    finally:
        stubs.credits, stubs.agent, stubs.estimated = None, None, False


def _leg_unknown_and_stale_figures_keep_the_ring(
    page: Page, base_url: str, sid: str, stubs: _BarStubs
) -> None:
    """#1194: the ring is never hidden. No figure reads "–" and says why; a
    figure the screen no longer shows stays, marked stale."""
    page.set_viewport_size(_PILL_PHONE)
    ring, label = page.locator("#contextRing"), page.locator("#contextRingLabel")
    why = "not reported since the last compaction"
    stubs.model, stubs.percent = None, None
    try:
        _open_by_row(page, base_url, sid)
        expect(ring).to_have_attribute("title", f"Context use unknown: {why}")
        expect(ring).to_have_attribute("data-state", "empty")
        expect(label).to_have_text("–")
        ring.click()
        expect(page.locator("#contextSheetContext dd")).to_have_text("–")
        expect(page.locator("#contextSheetNote")).to_have_text(f"Unknown: {why}.")
        page.locator("#contextSheetDone").click()

        stubs.percent, stubs.stale = 42, True
        _open_by_row(page, base_url, sid)
        expect(ring).to_have_attribute("data-state", "stale")
        expect(ring).to_have_attribute("aria-label", "Context window 42% used, last seen")
        expect(label).to_have_text("42%")
    finally:
        stubs.stale = False


def _leg_no_pill_when_the_model_is_unknown(
    page: Page, base_url: str, sid: str, stubs: _BarStubs
) -> None:
    page.set_viewport_size(_PILL_PHONE)
    stubs.model, stubs.percent = None, 42
    _open_by_row(page, base_url, sid)

    expect(page.locator("#contextRing")).to_be_visible()
    pill = page.locator("#terminalModel")
    expect(pill).to_be_hidden()
    expect(pill).to_have_text("")


def _leg_model_chip_switches_through_the_sheet(
    page: Page, base_url: str, sid: str, stubs: _BarStubs
) -> None:
    """A tap on a Copilot session's chip opens Switch model with the Copilot
    list and the current model checked. A pick is acknowledged at once: the chip
    shows it under way and follows the session's job to its end, changing model
    only once the server reports it; an unconfirmed one keeps the old model and
    says so, and a reload mid-switch shows the same state. The switch itself
    (Copilot's /model and its event log) is pinned by
    ``tests/unit/board/test_copilot_switch_route.py``."""
    page.set_viewport_size({"width": 390, "height": 844})
    stubs.model, stubs.agent, stubs.switch = "gpt-5.6-luna", "copilot", None
    _open_by_row(page, base_url, sid)
    posted = []

    def job(label: str, state: str, reason: str = "") -> dict:
        return {"key": posted[-1]["key"], "kind": "model_switch", "label": label, "state": state,
                "reason": reason, "detail": "", "attempts": 1}

    def switch(route) -> None:
        posted.append(route.request.post_data_json)
        target = posted[-1]["model"]
        stubs.switch = job(target, "running")
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "job": job(target, "received")}))

    page.route(re.compile(r".*/api/claude-code/sessions/[^/]+/model$"), switch)
    chip = page.locator("#terminalModel")
    sheet = page.locator("#modelSwitchSheet")
    rows = sheet.locator(".model-switch-pick")

    chip.click()
    expect(sheet).to_be_visible()
    expect(page.locator("#modelSwitchSheetNote")).to_contain_text("this session only")
    expect(rows.filter(has_text="gpt-5.6-luna")).to_have_attribute("aria-current", "true")
    expect(rows.filter(has_text="gpt-5.6-terra")).not_to_have_attribute("aria-current", "true")
    rows.filter(has_text="gpt-5.6-terra").click()
    expect(sheet).to_be_hidden()
    # Accepted: under way, and the old model stays until the server reports the new one.
    expect(chip).to_have_attribute("data-switch", "switching")
    expect(chip).to_have_text("gpt-5.6-luna")
    assert [p["model"] for p in posted] == ["gpt-5.6-terra"] and posted[0]["key"]
    chip.click()
    expect(sheet).to_be_hidden()  # a tap while it is under way only says so
    stubs.model, stubs.switch = "gpt-5.6-terra", None  # Copilot reported it
    wait_until(page, lambda: stubs.served == ("gpt-5.6-terra", None),
               "a sessions read carrying the switched model")
    expect(chip).to_have_text("gpt-5.6-terra")
    expect(chip).not_to_have_attribute("data-switch", re.compile(".+"))
    expect(page.locator("#toast")).to_contain_text("Switched to gpt-5.6-terra")

    chip.click()
    rows.filter(has_text="gpt-6-luna").first.click()
    expect(chip).to_have_attribute("data-switch", "switching")
    stubs.switch = job("gpt-6-luna", "unconfirmed", "Copilot didn't report the switch to gpt-6-luna")
    expect(chip).to_have_attribute("data-switch", "unconfirmed")
    expect(chip).to_have_text("gpt-5.6-terra")
    expect(page.locator("#toast")).to_contain_text("not confirmed")

    # A reload mid-switch shows the same state, from the session's row.
    stubs.switch = job("gpt-6-luna", "running")
    _open_by_row(page, base_url, sid)
    expect(chip).to_have_attribute("data-switch", "switching")
    stubs.switch = job("gpt-6-luna", "failed", "Switch not sent: nothing reached the terminal")
    expect(chip).to_have_attribute("data-switch", "unconfirmed")
    expect(chip).to_have_attribute("title", re.compile("nothing reached the terminal"))
    stubs.agent, stubs.switch = None, None


def _leg_terminal_bar_buttons_stay_within_viewport(
    page: Page, base_url: str, sid: str, stubs: _BarStubs
) -> None:
    """#514: at 320px every bar control lands fully inside the viewport.

    `.terminal-bar-actions` once had no `min-width: 0`, so as a flex item of
    the row-flex `.terminal-bar` it could never shrink below its buttons'
    summed width, and the last button was pushed past the screen edge, where
    `.terminal-overlay { overflow: hidden }` silently clipped it. Since #980
    and #981 the bar is ‹ Back · title · ring · Terminal⇄Chat · 🔊 · ⋮ and
    `#terminalOverlay .terminal-bar-actions` is `overflow-x: visible` (the
    Life OS bars that share the class keep scrolling, #886). #1223 put the
    context ring first in the group, a real 44px target like its neighbours.
    """
    page.set_viewport_size(_NARROW_VIEWPORT)
    stubs.model, stubs.percent = None, 42
    page.goto(f"{base_url}/?terminal={sid}", wait_until="domcontentloaded")
    page.wait_for_selector("#terminalOverlay:not([hidden])", timeout=OVERLAY_OPEN_MS)

    viewport_width = page.evaluate("window.innerWidth")
    assert viewport_width == _NARROW_VIEWPORT["width"]

    # .terminal-bar / .terminal-bar-actions are shared classes with the Life
    # OS doc-browser bar (#lifeOsBrowser) — scope to #terminalOverlay so the
    # measurement targets the actual open terminal, not the other (hidden,
    # zero-size) bar sharing the same class names. The context ring draws
    # once its stubbed route has answered, and says what it shows.
    ring = page.locator("#contextRing")
    expect(ring).to_be_visible()
    expect(ring).to_have_attribute("aria-label", "Context window 42% used")
    boxes = page.eval_on_selector_all(
        "#terminalOverlay .terminal-bar-actions .term-btn, #sessionMode",
        "els => els.map(el => el.getBoundingClientRect())",
    )
    assert len(boxes) == 3, "expected the context ring, ⋮ and the mode toggle in the group"
    for box in boxes:
        assert box["left"] >= 0, f"button left edge {box['left']} clipped before the viewport"
        assert box["right"] <= viewport_width, (
            f"button right edge {box['right']} overflows viewport width {viewport_width}"
        )

    # Back anchors the bar's left edge and ⋮ its right edge (#981); the
    # ring (#1223) and the mode toggle (#982) sit between them, on-screen.
    for selector in ("#terminalBack", "#contextRing", "#sessionMode", "#terminalMenu"):
        box = page.eval_on_selector(selector, "el => el.getBoundingClientRect()")
        assert box["left"] >= 0
        assert box["right"] <= viewport_width

    # The bar is a cluster, so the ring's 44px is real geometry (design.md
    # touch targets), not an expanded hit area overlapping the toggle.
    ring_box = page.eval_on_selector("#contextRing", "el => el.getBoundingClientRect()")
    toggle_box = page.eval_on_selector("#sessionMode", "el => el.getBoundingClientRect()")
    assert ring_box["width"] >= 44 and ring_box["height"] >= 44, f"ring target {ring_box}"
    assert ring_box["right"] <= toggle_box["left"], "the ring overlaps the mode toggle"

    # A tap opens the context sheet: the number, and no credits line for a
    # session whose screen shows none.
    ring.click()
    sheet = page.locator("#contextSheet")
    expect(sheet).to_be_visible()
    expect(page.locator("#contextSheetContext dd")).to_have_text("42%")
    expect(page.locator("#contextSheetCredits")).to_be_hidden()
    expect(page.locator("#contextSheetNote")).to_be_hidden()
    expect(page.locator("#contextRingLabel")).to_have_text("42%")
    page.locator("#contextSheetDone").click()
    expect(sheet).to_be_hidden()


def _leg_terminal_bar_fits_at_once_on_default_phone(
    page: Page, base_url: str, sid: str, stubs: _BarStubs, viewport: dict
) -> None:
    """Every bar button fits the default iPhone projection without scrolling.

    The second half of #514: with the Back button back at the uniform 44px and
    uniform 6px gaps, the full row must be fully visible at once on the
    suite's default iPhone 15 Pro Max (430px) viewport, with no internal
    scrolling and no clipped button. Five controls since #1223 (Back, the
    context ring, the Terminal⇄Chat toggle, Read aloud, ⋮ menu).
    """
    page.set_viewport_size(viewport)
    stubs.model, stubs.percent = None, 87
    _open_by_row(page, base_url, sid)

    viewport_width = page.evaluate("window.innerWidth")

    # The context ring (#1223) is drawn, here at a danger-tier 87%.
    ring = page.locator("#contextRing")
    expect(ring).to_be_visible()
    expect(ring).to_have_attribute("data-tier", "danger")

    # Equal-size contract: the Back button is the same 44px target as every
    # other bar button (the #496 64px widening is what tipped the row over);
    # the ring grows with its percentage label and is never narrower.
    widths = page.evaluate(
        "() => ['#terminalBack', '#terminalMenu', '#contextRing']"
        ".map(s => document.querySelector(s).getBoundingClientRect().width)"
    )
    assert abs(widths[0] - widths[1]) <= 1, f"bar buttons unequal widths: {widths}"
    assert min(widths) >= 44, f"a bar button under the 44px target: {widths}"
    # The toggle and the ring are the same 44px tall as their neighbours
    # (#982, #1223); the ring leads the group, then the toggle.
    toggle = page.eval_on_selector("#sessionMode", "el => el.getBoundingClientRect()")
    assert abs(toggle["height"] - widths[0]) <= 1, f"toggle height {toggle['height']} vs 44px controls"
    ring_box = page.eval_on_selector("#contextRing", "el => el.getBoundingClientRect()")
    assert abs(ring_box["height"] - widths[0]) <= 1, f"ring height {ring_box['height']} vs 44px controls"
    # The model pill (#1383) leads the group when a model is known; with none
    # it is hidden and not part of the visible order.
    order = page.eval_on_selector_all(
        "#terminalOverlay .terminal-bar-actions > *:not([hidden])",
        "els => els.map(el => el.id)",
    )
    assert order[:2] == ["contextRing", "sessionMode"], order

    # The actions group must not need its scroller on this width…
    group = page.eval_on_selector(
        "#terminalOverlay .terminal-bar-actions",
        "g => ({scrollWidth: g.scrollWidth, clientWidth: g.clientWidth})",
    )
    assert group["scrollWidth"] <= group["clientWidth"] + 1, (
        f"actions group scrolls on the default phone width: {group}"
    )

    # …and every button — without any scrolling — sits fully on-screen.
    buttons = page.eval_on_selector_all(
        "#terminalOverlay .terminal-bar .term-btn",
        "els => els.map(el => ({id: el.id, hidden: el.hidden,"
        " box: el.getBoundingClientRect()}))",
    )
    visible = [b for b in buttons if not b["hidden"]]
    assert len(visible) == 3, (
        f"expected all 3 bar buttons visible, hidden: "
        f"{[b['id'] for b in buttons if b['hidden']]}"
    )
    for b in visible:
        assert b["box"]["left"] >= 0, f"{b['id']} left edge {b['box']['left']} clipped"
        assert b["box"]["right"] <= viewport_width, (
            f"{b['id']} right edge {b['box']['right']} overflows viewport {viewport_width}"
        )


# The two-device leg waits out several real 5 s polls to show that nothing else is
# sent, so this sweep needs more than the suite's 120 s on a loaded box.
@pytest.mark.timeout(240)
def test_overlay_keeps_composer_reachable_on_a_phone(
    authed_page: Page, base_url: str, launched_pty_session: str, browser_name: str,
    browser: Browser, request: pytest.FixtureRequest,
) -> None:
    page = authed_page
    sid = launched_pty_session
    default_viewport = dict(page.viewport_size)
    stubs = _BarStubs(page)
    if browser_name == "chromium":
        # The phone rules also need a coarse pointer, which the desktop
        # projection lacks.
        cdp = page.context.new_cdp_session(page)
        cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
    page.set_viewport_size({"width": _GEOMETRIES[0][0], "height": _GEOMETRIES[0][1]})
    page.goto(f"{base_url}/?terminal={sid}", wait_until="load")
    page.wait_for_selector("#terminalOverlay:not([hidden])", timeout=OVERLAY_OPEN_MS)
    # The overlay shows before the pane attaches. attachTerminalPane then re-syncs
    # the compose bar, which hides the mic when the harness has no voice backend,
    # so the un-hide in _check_mode has to come after it. xterm opens straight
    # after that step, which makes its viewport the signal that the step has run.
    page.wait_for_selector("#terminalOverlay .xterm-viewport", timeout=OVERLAY_OPEN_MS)

    for geometry in _GEOMETRIES:
        page.set_viewport_size({"width": geometry[0], "height": geometry[1]})
        for mode in ("terminal", "chat"):
            _check_mode(page, mode, geometry)
    _check_no_scroll_chaining(page, browser_name)

    _leg_model_pill_sits_left_of_the_ring_and_the_header_still_fits(page, base_url, sid, stubs)
    _leg_credits_label_and_sheet(page, base_url, sid, stubs)
    _leg_long_title_is_one_line_and_the_bar_lints_clean(page, base_url, sid, stubs)
    _leg_title_keeps_the_code_headers_icon_and_words(page, base_url, sid, stubs)
    _leg_unknown_and_stale_figures_keep_the_ring(page, base_url, sid, stubs)
    _leg_no_pill_when_the_model_is_unknown(page, base_url, sid, stubs)
    _leg_model_chip_switches_through_the_sheet(page, base_url, sid, stubs)
    if browser_name == "webkit":
        # Phone-width row fit only reproduces under the iPhone projection.
        _leg_terminal_bar_buttons_stay_within_viewport(page, base_url, sid, stubs)
        _leg_terminal_bar_fits_at_once_on_default_phone(
            page, base_url, sid, stubs, default_viewport
        )
    leg_mirror_keeps_the_last_row_above_its_composer(page, base_url, sid)
    for width, height in ((390, 844), (1280, 800)):
        leg_terminal_follows_its_box(page, base_url, sid, width, height)
    # Only the autoboot stub child paints the full-screen frame this leg reads.
    if autoboot_enabled(request.config):
        leg_phone_terminal_survives_a_pc_browser_joining(page, browser, base_url, sid)
