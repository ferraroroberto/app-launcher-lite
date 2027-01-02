"""A skill's conversation history in the Team OS tab: the sheet, its search, Read, Rename and Resume.

Route-mocked with fictional data like the rest of the tab's test. It runs after the two-sources walk,
whose mocked skill list gives the second source's ``model-check`` skill a source to read history from.
The conversations read answers by the query it is sent, the resume POST is captured, and the read
and rename routes answer a fixed document and name.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Locator, Page, Route, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu
from tests.e2e.fixtures.waits import wait_until

_ROWS: List[Dict[str, Any]] = [
    {"file": "2026-12-02-0900-forecast-review.md", "path": ".claude/skills/model-check/conversations/2026-12-02-0900-forecast-review.md",
     "archived": False, "title": "Forecast review", "topic": "", "summary": "The quarterly forecast and its late inputs.",
     "date": "2026-12-02", "modified": 0, "readable": True, "oversized": False, "resumable": True, "reason": "",
     "live": "waiting", "pinned": False},
    {"file": "2026-11-20-1000-lunch.md", "path": ".claude/skills/model-check/conversations/archive/2026-11-20-1000-lunch.md",
     "archived": True, "title": "lunch", "topic": "", "summary": "",
     "date": "2026-11-20", "modified": 0, "readable": True, "oversized": False, "resumable": False,
     "reason": "Capture is from another harness, not Copilot; readable only.",
     "live": "none", "pinned": False},
]


def _answer(route: Route, queries: List[str]) -> None:
    query = parse_qs(urlparse(route.request.url).query).get("q", [""])[0]
    queries.append(query)
    rows = [r for r in _ROWS if query.lower() in (r["title"] + r["summary"]).lower()]
    route.fulfill(status=200, content_type="application/json", body=json.dumps({
        "skill": "model-check", "source": "toolkit", "available": True, "conversations": rows,
        "total": len(rows), "truncated": False, "indexed": True}))


def _walk_pins(page: Page, rows: Locator, pins: List[Any]) -> None:
    # Pin groups the row on top, and the menu keeps Resume and Pin first.
    rows.last.locator(".action-row-kebab").click()
    menu = open_row_menu(page)
    expect(menu.locator("[data-item]")).to_have_count(4)
    assert menu.locator("[data-item]").evaluate_all("els => els.map(e => e.dataset.item.split('-')[2])") == [
        "resume", "pin", "read", "rename"]
    menu.locator("[data-item=teamos-history-pin-btn]").click()
    heads = page.locator("#teamOsHistory .teamos-history-subhead")
    expect(heads).to_have_text(["Pinned", "Recent"])
    expect(rows.locator(".action-row-title")).to_have_text(["lunch", "Forecast review"])
    rows.first.locator(".action-row-kebab").click()
    open_row_menu(page).locator("[data-item=teamos-history-pin-btn]").click()
    expect(heads).to_have_count(0)
    assert [p["pinned"] for p in pins] == [True, False], pins


def _walk_rename(page: Page, rows: Locator, queries: List[str], renames: List[Any]) -> None:
    # Rename keeps the sheet and reads the list again.
    before = len(queries)
    rows.first.locator(".action-row-kebab").click()
    open_row_menu(page).locator("[data-item=teamos-history-rename-btn]").click()
    dialog = page.locator("#confirmDialog")
    dialog.locator("#confirmDialogInput").fill("Quarter plan")
    dialog.locator("#confirmDialogOk").click()
    expect(page.locator("#toast")).to_contain_text("Renamed to 2026-12-02-0900-quarter-plan.md")
    assert renames[-1]["slug"] == "quarter-plan" and renames[-1]["source"] == "toolkit", renames
    expect(page.locator("#teamOsHistory")).to_be_visible()
    assert len(queries) > before


_HISTORY_ROWS = "#teamOsHistory li.teamos-history-item"

# A touch swipe on a row: the edge it uncovered and the pane's word.
SWIPE = """([rows, index, dx]) => {
  const row = document.querySelectorAll(rows)[index];
  const surface = row.querySelector('.action-row-swipe-surface');
  const box = surface.getBoundingClientRect();
  const x = box.left + box.width / 2;
  const y = box.top + box.height / 2;
  const fire = (type, at) => surface.dispatchEvent(new PointerEvent(type, {
    bubbles: true, pointerId: 7, pointerType: 'touch', isPrimary: true, clientX: at, clientY: y }));
  fire('pointerdown', x);
  fire('pointermove', x + dx / 2);
  fire('pointermove', x + dx);
  const side = row.dataset.swipe || '';
  const pane = side && row.querySelector(`.action-row-swipe-pane[data-side="${side}"]`);
  const label = pane ? pane.textContent.trim() : '';
  fire('pointerup', x + dx);
  return { side, label };
}"""


def _walk_stop(page: Page, rows: Locator, resumes: List[Any]) -> None:
    """A running row offers Stop by swipe and first in its kebab; the stop ends its own
    session, the mark clears in place and Resume is back."""
    stops: List[str] = []
    running = _ROWS[0]
    before = {key: running[key] for key in ("live", "pinned")}

    def _stop(route: Route) -> None:
        stops.append(route.request.url.rsplit("/", 2)[1])
        running.update(live="none", live_sessions=[])
        route.fulfill(json={"ok": True})

    page.route(re.compile(r".*/api/claude-code/sessions/[^/]+/stop$"), _stop)
    page.route(re.compile(r".*/api/claude-code/sessions$"), lambda route: route.fulfill(json={"sessions": [
        {"session_id": sid, "name": "model-check", "kind": "remote", "alive": True}
        for sid in ("s-other", "s-run")]}))
    search = page.locator("#teamOsHistory input[type=search]")

    def _run_again(query: str) -> None:
        running.update(live="running", live_sessions=["s-run"])
        search.fill(query)
        expect(rows.first.locator(".action-row-status")).to_have_attribute("data-status", "running")

    _run_again("forecast")
    rows.first.locator(".action-row-kebab").click()
    menu = open_row_menu(page)
    expect(menu.locator(".row-menu-label").first).to_have_text("Quit session")
    expect(menu.locator("[data-item=teamos-history-resume-btn]")).to_have_count(0)
    menu.locator("[data-item=teamos-history-stop-btn]").click()
    wait_until(page, lambda: stops == ["s-run"], "the stop POST")
    expect(rows.first.locator(".action-row-status")).to_have_count(0)
    rows.first.locator(".action-row-kebab").click()
    expect(open_row_menu(page).locator(".row-menu-label").first).to_have_text("Resume")
    page.keyboard.press("Escape")
    # Not running, the swipe still resumes: a short one only uncovers the pane.
    assert page.evaluate(SWIPE, [_HISTORY_ROWS, 0, 90]) == {"side": "leading", "label": "Resume"}
    page.locator("#teamOsHistoryTitle").click()

    _run_again("quarterly")
    assert page.evaluate(SWIPE, [_HISTORY_ROWS, 0, 330]) == {"side": "leading", "label": "Quit"}
    wait_until(page, lambda: stops == ["s-run", "s-run"], "the swiped stop")
    expect(rows.first.locator(".action-row-status")).to_have_count(0)
    assert not resumes, resumes

    running.update(before)
    running.pop("live_sessions")
    search.fill("")
    expect(rows).to_have_count(2)


def walk_history(page: Page) -> None:
    queries: List[str] = []
    resumes: List[Any] = []
    renames: List[Any] = []

    def _resume(route: Route) -> None:
        resumes.append((route.request.url, route.request.post_data_json))
        route.fulfill(json={"launched": "model-check", "source": "toolkit", "session": {
            "session_id": "s-hist", "kind": "remote", "name": "model-check"}})

    def _rename(route: Route) -> None:
        renames.append(route.request.post_data_json)
        route.fulfill(json={"renamed": "x", "to": "y", "name": "2026-12-02-0900-quarter-plan.md"})

    page.route(re.compile(r".*/api/team-os/sources/toolkit/skills/model-check/conversations(\?.*)?$"),
               lambda route: _answer(route, queries))
    page.route(re.compile(r".*/api/team-os/sources/toolkit/skills/model-check/conversations/resume$"), _resume)
    pins: List[Any] = []

    def _pin(route: Route) -> None:
        pins.append(route.request.post_data_json)
        next(r for r in _ROWS if r["file"] == pins[-1]["file"])["pinned"] = pins[-1]["pinned"]
        route.fulfill(json={"ok": True})

    page.route(re.compile(r".*/api/team-os/sources/toolkit/skills/model-check/conversations/pin$"), _pin)
    page.route(re.compile(r".*/api/team-os/file/rename$"), _rename)
    page.route(re.compile(r".*/api/team-os/file\?.*$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(
            {"path": "x", "name": "x.md", "truncated": False, "content": "# Forecast\n\nA late **input**."})))

    toolkit = page.locator("#teamOsList > details.list-fold").nth(1).locator("li.teamos-item")
    toolkit.first.locator(".action-row-kebab").click()
    open_row_menu(page).locator("[data-item=teamos-history-btn]").click()
    sheet = page.locator("#teamOsHistory")
    expect(sheet).to_be_visible()
    expect(page.locator("#teamOsHistoryTitle")).to_have_text("model-check history")
    rows = page.locator("#teamOsHistory .teamos-history-list li.teamos-history-item")
    expect(rows.locator(".action-row-title")).to_have_text(["Forecast review", "lunch"])
    expect(rows.first).to_contain_text("The quarterly forecast and its late inputs.")
    expect(rows.last).to_contain_text("archived · read only")
    expect(rows.first.locator(".action-row-status")).to_have_attribute("data-status", "waiting")
    expect(rows.last.locator(".action-row-status")).to_have_count(0)
    surface(page, "team.history-sheet")

    _walk_pins(page, rows, pins)

    # The search is read by the server and says so when nothing matches.
    page.locator("#teamOsHistory input[type=search]").fill("forecast")
    expect(rows).to_have_count(1)
    assert queries[-1] == "forecast", queries
    page.locator("#teamOsHistory input[type=search]").fill("zzz")
    expect(page.locator("#teamOsHistory .teamos-history-list")).to_contain_text("No conversation matches “zzz”.")
    page.locator("#teamOsHistory input[type=search]").fill("")
    expect(rows).to_have_count(2)

    # A read-only row greys Resume with the library's reason and spawns nothing.
    rows.last.locator(".action-row-kebab").click()
    expect(page.locator('[data-surface="team.history-menu"]')).to_be_visible()
    surface(page, "team.history-menu")
    blocked = open_row_menu(page).locator("[data-item=teamos-history-resume-btn]")
    expect(blocked).to_have_attribute("aria-disabled", "true")
    blocked.click(force=True)
    assert not resumes
    page.keyboard.press("Escape")

    # A tap reads the capture in the document sheet, on top of this one.
    rows.first.locator(".action-row-main").click()
    expect(page.locator("#teamOsDoc")).to_be_visible()
    expect(page.locator("#teamOsFileContent h1")).to_have_text("Forecast")
    page.locator("#teamOsDocDone").click()

    _walk_rename(page, rows, queries, renames)
    _walk_stop(page, rows, resumes)

    # Resume names the capture's file, never a session id, and the sheet closes over the session.
    rows.first.locator(".action-row-kebab").click()
    open_row_menu(page).locator("[data-item=teamos-history-resume-btn]").click()
    expect(page.locator("#toast")).to_contain_text("Reopened Forecast review")
    url, body = resumes[-1]
    assert url.endswith("/api/team-os/sources/toolkit/skills/model-check/conversations/resume"), url
    assert body["file"] == "2026-12-02-0900-forecast-review.md" and "sid" not in body, body
    expect(sheet).to_be_hidden()
