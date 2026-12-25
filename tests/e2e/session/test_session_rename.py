"""Manual session rename (issue #458) — Coding tab row + Board drawer.

A launcher-native rename that wins over every auto-derived title source
(see ``sessions.js::sessionTitle`` and ``test_session_title_naming.py``'s
pure-function pin). These tests drive the actual UI: click the pencil icon,
fill the shared ``#sessionRenameDialog``, submit, and confirm both the POST
body and the on-screen title update — the Coding tab via a re-fetch, the
Board drawer optimistically (its drawer stays open across a rename, so it
patches the card in place rather than re-fetching — see board.js).
"""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e.fixtures.ui import open_row_menu, open_session_row, stub_session_mirror
from tests.e2e.fixtures.waits import stable_eval, wait_until
from tests.e2e.jobs.test_jobs_log_copy import _CLIPBOARD_MOCK

pytestmark = pytest.mark.smoke

_CODING_SID = "s-rename-coding"
_BOARD_SID = "s-rename-board"

# Counts the /api/board bodies the page has parsed (jsonVerdict's
# `res.json()`), so a test knows when a held Board read has been acted on.
_COUNT_BOARD_BODIES = r"""
(() => {
  window.__boardBodies = 0;
  const json = Response.prototype.json;
  Response.prototype.json = function () {
    const board = /\/api\/board$/.test(new URL(this.url).pathname);
    return json.call(this).then(function (v) {
      if (board) window.__boardBodies += 1;
      return v;
    });
  };
})()
"""

# `kind` and `agent` are read from `state` on every request when set there,
# so one page can turn the row into another shape.
def _mock_sessions_list(
    page: Page,
    state: dict,
    *,
    kind: str = "pty",
    agent: str = "copilot",
) -> None:
    def _handler(route):
        route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"sessions": [{
                "session_id": _CODING_SID,
                "kind": state.get("kind", kind),
                "agent": state.get("agent", agent),
                "project_dir": "E:/stubfolder/renameproj",
                "name": "renameproj",
                "alive": True,
                "started_at": "2026-07-08T11:30:00Z",
                "live_title": "",
                "prompt_title": "",
                "manual_title": state["manual_title"],
                "web_url": state.get("web_url", ""),
            }]}),
        )

    page.route(re.compile(r".*/api/claude-code/sessions$"), _handler)


def _mock_rename(page: Page, sid: str, state: dict, captured: dict) -> None:
    def _handler(route):
        captured["method"] = route.request.method
        captured["body"] = route.request.post_data_json
        state["manual_title"] = captured["body"].get("title", "")
        route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({
                "session_id": sid, "manual_title": state["manual_title"],
            }),
        )

    page.route(re.compile(r".*/api/claude-code/sessions/" + sid + r"/rename$"), _handler)


def _board_body(manual_title: str) -> str:
    """One live Board card, carrying ``manual_title`` as the real
    ``/api/board`` does (``board_sessions.py`` reads the session-host's)."""
    return _json.dumps({
        "generated_at": "2026-07-08T12:00:00Z",
        "columns": {
            "backlog": [], "your_turn": [], "other": [], "done": [],
            "claude_turn": [{
                "session_id": _BOARD_SID,
                "kind": "pty",
                "agent": "copilot",
                "project_dir": "E:/stubfolder/boardrenameproj",
                "name": "boardrenameproj",
                "alive": True,
                "started_at": "2026-07-08T11:30:00Z",
                "live_title": "",
                "prompt_title": "",
                "manual_title": manual_title,
                "project": "boardrenameproj",
                "status": "working",
                "age_seconds": 60,
            }],
        },
        "github": {"fetched_at": "2026-07-08T11:00:00Z", "error": None},
        "sessions_state": {
            "available": True, "stale": False,
            "updated_at": "2026-07-08T11:58:00Z",
        },
    })


def _mock_board(page: Page, state: dict | None = None) -> None:
    """Serve the Board. `state`, when given, is the dict `_mock_rename`
    writes, read on every request, so a read after a rename returns the new
    title as the server does (#1573)."""
    state = state if state is not None else {"manual_title": ""}
    page.route(
        re.compile(r".*/api/board(?:\?.*)?$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_board_body(state["manual_title"]),
        ),
    )
    # The chief's plan rides every Board read (#1279): left to the real
    # server, its timing gates when a Board payload renders (#510, #1573).
    page.route(
        re.compile(r".*/api/board/chief-plan$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"state": "empty"}),
        ),
    )
    page.route(
        re.compile(r".*/api/board/sessions/" + _BOARD_SID + r"/exchange$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"available": False, "reason": "no_exchange"}),
        ),
    )
    # #510/#680: the real /api/claude-code/git-status boot fetch is
    # git-subprocess-backed and non-deterministic in timing; its completion
    # calls renderBoard() whenever the Board tab is active
    # (apps-coding.js::refreshGitStatus; an open drawer is kept since #958),
    # which rebuilds the card DOM out from under an in-progress interaction
    # before the drawer opens. Stubbed
    # in the shared helper so every test here gets it, not just the ones
    # that remembered to ask.
    page.route(
        re.compile(r".*/api/claude-code/git-status$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"projects": []}),
        ),
    )


def _open_rename(page: Page, row) -> None:
    """Open Rename for a running-sessions row.

    #1025 removed the row's actions gear, so Rename is reached through the
    session overlay the row tap opens: its ⋮ menu holds Rename (#981). The
    mirror stub keeps a full-control row's tap in-page on the Chromium
    projection (#282); a detached row never mirrors and ignores it.
    """
    stub_session_mirror(page)
    open_session_row(page, row)
    page.locator("#terminalMenu").click()
    menu = page.locator(".terminal-menu")
    expect(menu).to_be_visible()
    menu.locator('button[aria-label="Rename session"]').click()


def _open_board_rename_dialog(page: Page):
    """Board tab -> first card -> its drawer's kebab -> Rename. Returns the card."""
    card = page.locator(
        '.board-list[data-col="claude_turn"] li.board-item'
    ).first.locator("button.board-card")
    expect(card.locator(".board-card-title")).to_have_text(
        "boardrenameproj", timeout=10_000
    )
    card.click()

    drawer = page.locator(".board-drawer")
    expect(drawer).to_be_visible()
    # Rename lives in the drawer's kebab menu (#1502).
    drawer.locator(".board-drawer-kebab").click()
    open_row_menu(page).locator("[data-item=board-rename-btn]").click()
    return card


def _assert_modal_contract(page: Page) -> None:
    """The fleet modal contract (design.md components.modal): a square ×
    close in the *header* plus exactly one full-width primary Save in the
    footer; dismissal is via the × / Escape / backdrop, never a footer Cancel.
    This is what clears the /design-sync modal-header + modal-footer FAILs."""
    # Header × close: this dialog deliberately promotes the compact modal
    # close to the same real 44px geometry as its adjacent Link control while
    # retaining the vendored `detail-close` visual treatment. It still sits in the
    # header above the input, never in the footer.
    close = page.locator("#sessionRenameCancel")
    expect(close).to_have_class(re.compile(r"\bdetail-close\b"))
    close_box = close.bounding_box()
    field = page.locator("#sessionRenameInput").bounding_box()
    save = page.locator("#sessionRenameForm button[type='submit']").bounding_box()
    assert close_box and field and save
    assert close_box["width"] == 44 and close_box["height"] == 44, (
        f"× close does not match the 44px Link control: "
        f"{close_box['width']}x{close_box['height']}"
    )
    assert abs(close_box["width"] - close_box["height"]) <= 2
    assert close_box["y"] < field["y"], "× close must sit in the header, above the input"

    # Footer: exactly one action, and it is the full-width primary Save — its
    # width matches the input field (both stretch to the dialog content box),
    # never a half-row paired with a Cancel.
    footer_buttons = page.locator("#sessionRenameForm .detail-actions button")
    expect(footer_buttons).to_have_count(1)
    expect(footer_buttons).to_have_text(re.compile(r"Save"))
    assert save["width"] >= field["width"] - 3, (
        f"Save width {save['width']} is not full-width vs field {field['width']}"
    )
    assert save["width"] > close_box["width"] * 3, (
        "footer Save reads as a narrow paired button, not the full-width primary"
    )


def _assert_copy_link_follows_a_late_link(page: Page, row, state: dict) -> None:
    """A view opened before its session had a link: the list is read under the
    view until the link is there, Copy link uses it, and the list's reads stop.
    The open view still reads its own row each tick (the bar's title and chip),
    so one read per tick is that, and two is the list as well."""
    reads: list = []
    page.on("request", lambda r: reads.append(r.url)
            if r.url.endswith("/api/claude-code/sessions") else None)
    # Below the wide layout, where the list poll pauses under the view.
    page.set_viewport_size({"width": 390, "height": 844})
    open_session_row(page, row)

    def reads_in_one_tick() -> int:
        before = len(reads)
        _fake_clock.jump_interval(page, 5_000, "fetchSessions")
        return len(reads) - before

    # The task id is written after the view is already open.
    link = "https://ghe.example.com/copilot/tasks/synthetic-late-task"
    state["web_url"] = link
    with page.expect_response(re.compile(r".*/api/claude-code/sessions$")):
        assert reads_in_one_tick() == 2

    page.locator("#terminalMenu").click()
    page.get_by_role("menuitem", name="Copy session link").click()
    expect(page.locator("#toast")).to_have_text(re.compile("Copilot web link copied"))
    assert page.evaluate("() => window.__copied") == [link]

    assert reads_in_one_tick() == 1, "the list is still read once the link is there"


@pytest.mark.iphone
def test_full_control_rename_keeps_the_modal_contract_and_wins(
    authed_page: Page, base_url: str
) -> None:
    """One dialog, two contracts: the modal shape (#545 supersedes #484) and
    the rename itself winning over the launch name on the Coding row. Then the
    same view's Copy link, for a link that comes after the view is open."""
    state = {"manual_title": ""}
    captured: dict = {}
    _fake_clock.install(authed_page)
    authed_page.add_init_script(_CLIPBOARD_MOCK)
    _mock_sessions_list(authed_page, state)
    _mock_rename(authed_page, _CODING_SID, state, captured)

    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    row = authed_page.locator(f'#sessionsList li[data-session-id="{_CODING_SID}"]')
    expect(row.locator(".name")).to_have_text("renameproj", timeout=10_000)

    _open_rename(authed_page, row)
    expect(authed_page.locator("#sessionRenameDialog")).to_be_visible()
    _assert_modal_contract(authed_page)

    expect(authed_page.locator("#sessionRenameInput")).to_have_value("renameproj")
    authed_page.locator("#sessionRenameInput").fill("My custom title")
    authed_page.locator("#sessionRenameForm button[type='submit']").click()
    authed_page.wait_for_function(
        "() => !document.getElementById('sessionRenameDialog').open",
        timeout=3_000,
    )
    assert captured.get("method") == "POST"
    assert captured.get("body") == {"title": "My custom title"}
    # On a phone-sized view the sessions poll pauses under the overlay once
    # the session has its link (`main.js`), and closing the overlay refreshes
    # the list, so the row's new name is read after Back, not under it.
    authed_page.locator("#terminalBack").click()
    expect(authed_page.locator("#terminalOverlay")).to_be_hidden()
    expect(row.locator(".name")).to_have_text("My custom title", timeout=10_000)

    _assert_copy_link_follows_a_late_link(authed_page, row, state)


@pytest.mark.iphone
def test_board_drawer_rename_is_clickable_at_narrow_widths_and_patches_the_card(
    authed_page: Page, base_url: str
) -> None:
    # Regression for #473: below ~1150px the desktop board grid
    # (styles/board/board.css `@media (min-width: 700px) and (pointer: fine)`) let the
    # drawer-actions row overflow past its own column — the empty "Your
    # turn" column (stretched tall by CSS Grid's default row `align-items:
    # stretch` once the drawer expands its sibling) then won by paint order
    # and swallowed the click. The `minmax(0, 1fr)` grid on
    # `.board-drawer-actions` (#984, #1502) keeps the row and its kebab menu
    # inside its own column at every width in this range. One page walks the
    # widths, closing the dialog and the drawer between them, and renames at
    # the last. One state for both routes, so a Board poll after the rename
    # serves the new title as the real server does (#1573).
    state = {"manual_title": ""}
    captured: dict = {}
    _mock_board(authed_page, state)
    _mock_rename(authed_page, _BOARD_SID, state, captured)
    authed_page.set_viewport_size({"width": 700, "height": 800})
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.locator("#tabBoard").click()
    expect(authed_page.locator("#paneBoard")).to_be_visible()

    dialog = authed_page.locator("#sessionRenameDialog")
    drawer = authed_page.locator(".board-drawer")
    for width in (700, 900, 1100):
        authed_page.set_viewport_size({"width": width, "height": 800})
        card = _open_board_rename_dialog(authed_page)
        expect(dialog).to_be_visible()
        if width == 1100:
            break
        authed_page.locator("#sessionRenameCancel").click()
        expect(dialog).to_be_hidden()
        card.click()
        expect(drawer).to_be_hidden()

    # The patch renders in the same task that closes the dialog, so the title
    # read when `close` fires is the patch's, not a later Board poll's: a
    # poll now serves the new title too, and the final check alone would
    # pass without any patch.
    authed_page.evaluate(
        """() => document.getElementById('sessionRenameDialog')
            .addEventListener('close', () => {
              const t = document.querySelector(
                '.board-list[data-col="claude_turn"] .board-card-title');
              window.__titleAtClose = t ? t.textContent : null;
            }, { once: true })"""
    )
    authed_page.locator("#sessionRenameInput").fill("Board custom title")
    authed_page.locator("#sessionRenameForm button[type='submit']").click()

    authed_page.wait_for_function(
        "() => window.__titleAtClose !== undefined", timeout=3_000,
    )
    assert captured.get("body") == {"title": "Board custom title"}
    # Optimistic in-place patch — the title updates without waiting for the
    # next /api/board poll…
    assert authed_page.evaluate("() => window.__titleAtClose") == "Board custom title"
    # …and stays, now that a poll serves it as well.
    expect(card.locator(".board-card-title")).to_have_text("Board custom title")


def test_board_read_in_flight_across_a_rename_keeps_the_patch(
    authed_page: Page, base_url: str
) -> None:
    """#1573: a Board poll sent before the rename and answered after it
    carries the old title. Rendered, it undid the optimistic patch until the
    next poll — the under-load red of the test above."""
    _fake_clock.install(authed_page)
    authed_page.add_init_script(_COUNT_BOARD_BODIES)
    state = {"manual_title": ""}
    captured: dict = {}
    _mock_board(authed_page, state)
    _mock_rename(authed_page, _BOARD_SID, state, captured)
    held: list = []
    hold = {"next": False}

    def _board(route):
        # Registered after _mock_board, so matched first: park the one read
        # asked for, pass every other through.
        if hold["next"]:
            hold["next"] = False
            held.append(route)
            return
        route.fallback()

    authed_page.route(re.compile(r".*/api/board(?:\?.*)?$"), _board)

    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.locator("#tabBoard").click()
    card = _open_board_rename_dialog(authed_page)
    title = card.locator(".board-card-title")
    expect(authed_page.locator("#sessionRenameDialog")).to_be_visible()
    authed_page.locator("#sessionRenameInput").fill("Board custom title")

    # The poll goes out before the rename and is still unanswered after it.
    hold["next"] = True
    _fake_clock.jump_interval(authed_page, 5_000, "fetchBoard")
    wait_until(authed_page, lambda: bool(held), "a Board poll in flight")
    authed_page.locator("#sessionRenameForm button[type='submit']").click()
    expect(title).to_have_text("Board custom title")
    assert captured.get("body") == {"title": "Board custom title"}

    # Answered now, with what the server held when the poll reached it. The
    # page has acted on it once its body is parsed: fetchBoard() resumes in
    # the same microtask checkpoint as the counter below.
    bodies = authed_page.evaluate("() => window.__boardBodies")
    held[0].fulfill(
        status=200, content_type="application/json", body=_board_body(""),
    )
    authed_page.wait_for_function("n => window.__boardBodies > n", arg=bodies)
    # One read, not an auto-retrying expect: the next poll serves the new
    # title, so a retry would pass straight through a revert.
    assert stable_eval(title, "el => el.textContent") == "Board custom title"
