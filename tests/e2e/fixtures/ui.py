"""Page-driving helpers shared by the browser tests: nav tabs, session rows, Settings sheets, row menus."""

from __future__ import annotations

import json
import logging
import re
import time
import warnings

from playwright.sync_api import Page, expect

from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS

logger = logging.getLogger(__name__)


# --------------------------------------------------- opening a session row
#
# #1025 removed the running-sessions row's actions gear, which used to be the
# one-tap way into a specific mode (its menu held Terminal / Chat / Rename /
# Stop). The row is now a single tappable button, so a test that wants a mode
# or a session action goes in through the overlay the tap opens. These two
# helpers are that path, shared so the ~7 files that used the gear don't each
# grow their own version.


def stub_session_mirror(page: Page) -> None:
    """Answer the PC-mirror POST with ``mirrored: false``.

    On a **desktop** browser (``pointer: fine`` — the Chromium projection,
    never the iPhone one) a tap on a *full-control* row opens a dedicated PC
    Edge window instead of the in-page overlay (#282). ``mirrored: false`` is
    the server's own "mirroring is disabled" answer and ``openSession``'s
    supported fall-through to the in-page overlay, so stubbing it is what lets
    one row-tap test run on both projections rather than skipping Chromium.

    A test whose subject *is* the mirror must not use this — see
    ``test_edge_mirror_close.py``.
    """
    page.route(
        re.compile(r".*/api/claude-code/sessions/[^/]+/mirror$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"mirrored": false}'
        ),
    )


def open_session_row(page: Page, row, mode: str | None = None) -> None:
    """Tap a running-sessions row and leave the overlay open in ``mode``.

    ``mode`` (``"terminal"`` / ``"chat"``) taps the bar's segmented toggle
    after the overlay opens; ``None`` accepts whatever mode the row opened in
    (a full-control row's last-viewed, a detached one's Chat). Call
    ``stub_session_mirror`` first when the row is full-control and the test
    runs on the Chromium projection.

    Uses the pool-wide ``OVERLAY_OPEN_MS`` budget (#887), never a literal.
    """
    row.locator(".session-open").click()
    page.wait_for_selector("#terminalOverlay:not([hidden])", timeout=OVERLAY_OPEN_MS)
    if mode is not None:
        seg = "#sessionModeChat" if mode == "chat" else "#sessionModeTerminal"
        page.locator(seg).click()
        expect(page.locator("#terminalOverlay")).to_have_attribute("data-mode", mode)


def session_menu_rows(page: Page, labels: list) -> list:
    """The session ⋮ menu's ``labels`` as this viewport shows them: outside the
    wide layout (layout.js WIDE_LAYOUT_QUERY) Full screen sits before Quit session."""
    if page.evaluate("matchMedia('(min-width: 1100px) and (pointer: fine)').matches"):
        return labels
    at = labels.index("Quit session")
    return labels[:at] + ["Full screen"] + labels[at:]


def assert_session_menu_covers(page: Page, listed: list) -> None:
    """Every command the row menu ``listed`` is in the open session view's menu
    under the same name; the three that only open a view of the row are not commands."""
    page.locator("#terminalMenu").click()
    detail = page.locator(".terminal-menu .row-menu-label")
    expect(detail.last).to_have_text("Quit session")
    missing = set(listed) - {"Terminal", "Chat", "Open in new window"} - set(detail.all_inner_texts())
    assert not missing, f"the row menu names what the session menu does not: {missing}"


# --------------------------------------------------- switching tabs

# Records every trusted pointer event the page receives and whether its target
# sits inside the tab being opened. Installed after the page is up and before
# the tap, so the record holds this one tap and nothing from the boot.
_TAP_RECORDER_JS = """(tabSel) => {
  const rec = { reached: 0, events: [] };
  const describe = (el) => el && el.tagName
    ? el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
      (el.getAttribute('class') ? '.' + el.getAttribute('class').trim().split(/\\s+/).join('.') : '')
    : String(el);
  for (const type of ['pointerdown', 'mousedown', 'mouseup', 'click']) {
    window.addEventListener(type, (ev) => {
      if (!ev.isTrusted) return;
      const inTab = !!(ev.target && ev.target.closest && ev.target.closest(tabSel));
      if (type === 'click' && inTab) rec.reached += 1;
      if (rec.events.length < 12) rec.events.push(type + ':' + describe(ev.target) + (inTab ? '' : ' (outside the tab)'));
    }, true);
  }
  window.__e2eTabTap = rec;
}"""


def open_tab(page: Page, base_url: str, tab: str, pane: str) -> None:
    """Load the app and tap the nav tab ``tab`` until its ``pane`` shows.

    The tap is checked on the signal that decides it: did a trusted ``click``
    reach the tab? Playwright's ``click()`` returns once the browser has
    handled the input, so the answer is in the page by then, with no wait.
    Under full-suite load a WebKit tap has come back done while the default tab
    stayed selected, the state of a ``click`` that never reached the tab
    (nothing in the app switches it back). Such a tap is re-sent once and named
    in a warning, with the events the page did receive. A click that
    reached the tab while its pane stayed hidden is the app's fault, and fails
    as such.
    """
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.wait_for_selector(tab, state="attached", timeout=5_000)
    page.evaluate(_TAP_RECORDER_JS, tab)
    target = page.locator(tab)
    target.click()
    record = page.evaluate("() => window.__e2eTabTap")
    if not record["reached"]:
        note = (f"tap on {tab} never reached it (events seen: {record['events'] or 'none'}); "
                "tapping again")
        logger.warning("⚠️ %s", note)
        warnings.warn(f"e2e input lost: {note}", stacklevel=2)
        target.click()
        record = page.evaluate("() => window.__e2eTabTap")
        if not record["reached"]:
            raise AssertionError(
                f"two taps on {tab} never reached it; events seen: {record['events'] or 'none'}"
            )
    expect(page.locator(pane), f"a click reached {tab} but {pane} stayed hidden").to_be_visible()


def open_settings(page: Page) -> None:
    """Open Settings from the current tab's page-header gear (#1131)."""
    page.locator(".pane:not([hidden]) .settings-open-btn").first.click()
    expect(page.locator("#paneSettings")).to_be_visible()


def close_settings(page: Page) -> None:
    """Close the Settings page; the tab underneath is what shows again."""
    page.locator("#paneSettings .settings-page-close").click()
    expect(page.locator("#paneSettings")).to_be_hidden()


def open_settings_sheet(page: Page, sheet_id: str) -> None:
    """Open Settings and tap the row that opens ``sheet_id`` (#1435).

    ``sheet_id`` is a top-level sheet (``foldersSheet``, ``chiefSheet``,
    ``launchDefaultsSheet`` …). For one agent's sheet use
    ``open_agent_sheet``. Settings is opened first unless it already shows.
    """
    if not page.locator("#paneSettings").is_visible():
        open_settings(page)
    page.locator(f'#paneSettings [data-sheet="{sheet_id}"]').click()
    expect(page.locator(f"#{sheet_id}")).to_be_visible()


def open_agent_sheet(page: Page) -> None:
    """Open Settings › Coding agent, the one Copilot sheet."""
    open_settings_sheet(page, "copilotSheet")


def close_settings_sheets(page: Page) -> None:
    """Close whichever Settings sheet is open with its Done (#1435), or its
    header ✕ when the primary has a job of its own.

    An open modal sheet makes the rest of the page inert, the nav included,
    so a test that taps a tab or a row after a sheet must close it first.
    """
    sheet = page.locator("dialog.settings-sheet[open]")
    if sheet.count():
        done = sheet.locator(".detail-actions [data-sheet-close]")
        (done if done.count() else sheet.locator(".detail-header .detail-close")).click()
    expect(page.locator("dialog.settings-sheet[open]")).to_have_count(0)


def open_row_menu(page: Page):
    """The open row menu (any ⋮ kebab's). The vendored row-menu (#1565)
    mounts a menu only while it is open, on <body> (or the open <dialog>),
    never inside its row, so a row-scoped locator cannot reach it. At most
    one is open at a time, so this page-wide locator is that one."""
    return page.locator(".row-menu")


class HeldUploads:
    """Route-mock an upload endpoint and answer each request when the test says.

    The composer's attach queue (#1354) is a run of sequential requests; a
    stub that answers at once leaves no moment in which "Uploading 2 of 3" is
    on screen. Each request is parked here instead, and the test settles it
    with :meth:`ok` / :meth:`fail` — so the state between two uploads is held
    still for as long as an assertion needs, with no sleep to tune. Requests
    keep their arrival order, and :attr:`count` is how many have arrived.
    """

    def __init__(self, page: Page, pattern: "re.Pattern[str]") -> None:
        self._page = page
        self.routes: list = []
        page.route(pattern, lambda route: self.routes.append(route))

    @property
    def count(self) -> int:
        return len(self.routes)

    def wait_for(self, n: int, timeout_s: float = 15.0) -> None:
        """Block until ``n`` requests have arrived (each poll lets the page run)."""
        deadline = time.monotonic() + timeout_s
        while len(self.routes) < n:
            if time.monotonic() > deadline:
                raise AssertionError(f"only {len(self.routes)} of {n} uploads arrived")
            self._page.wait_for_timeout(50)

    def ok(self, index: int, path: str) -> None:
        self.routes[index].fulfill(
            status=200, content_type="application/json", body=json.dumps({"path": path}),
        )

    def fail(self, index: int, detail: str) -> None:
        self.routes[index].fulfill(
            status=400, content_type="application/json", body=json.dumps({"detail": detail}),
        )


# --------------------------------------------------- the connection status
#
# The page's OWN setTerminalStatus: the live module instance, resolved from the
# resource timeline (the module's stamped URL), so the status goes through the
# real code path rather than a hand-rolled DOM write. Even the unstamped
# fallback shares the live `els`: the server stamps every served module's
# imports, so it imports the same `state.js?v=` instance the page already holds.
_SET_STATUS_JS = r"""
async (message) => {
  const url = performance.getEntriesByType('resource')
    .map((r) => r.name)
    .find((n) => n.includes('/static/terminal/terminal-connection.js?v='))
    || '/static/terminal/terminal-connection.js';
  const { setTerminalStatus } = await import(url);
  setTerminalStatus(message, message ? { icon: 'lock' } : undefined);
}
"""


def set_terminal_status(page: Page, message: str | None) -> None:
    """Show ``message`` (None clears it) through the page's own ``setTerminalStatus``, with its leading icon."""
    page.evaluate(_SET_STATUS_JS, message)


# Init script: records every resize frame the page sends into
# window.__resizeFrames, before any app script runs (add_init_script).
RECORD_RESIZE_FRAMES = r"""
(() => {
  // A page can be given this twice; a second wrapper would count each frame twice.
  if (window.__resizeFrames) return;
  window.__resizeFrames = [];
  const send = WebSocket.prototype.send;
  WebSocket.prototype.send = function (data) {
    try {
      const msg = JSON.parse(data);
      if (msg && msg.type === 'resize') {
        window.__resizeFrames.push({ rows: msg.rows, cols: msg.cols });
      }
    } catch (_) { /* not a JSON control frame */ }
    return send.apply(this, arguments);
  };
})();
"""


def set_page_hidden(page: Page, hidden: bool) -> None:
    """Fire the ``visibilitychange`` a tab switch or a screen lock would."""
    page.evaluate(
        """(hidden) => {
          Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
          document.dispatchEvent(new Event('visibilitychange'));
        }""",
        hidden,
    )
