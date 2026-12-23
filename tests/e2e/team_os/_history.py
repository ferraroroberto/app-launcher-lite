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

from playwright.sync_api import Page, Route, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu

_ROWS: List[Dict[str, Any]] = [
    {"file": "2026-12-02-0900-forecast-review.md", "path": ".claude/skills/model-check/conversations/2026-12-02-0900-forecast-review.md",
     "archived": False, "title": "Forecast review", "topic": "", "summary": "The quarterly forecast and its late inputs.",
     "date": "2026-12-02", "modified": 0, "readable": True, "oversized": False, "resumable": True, "reason": ""},
    {"file": "2026-11-20-1000-lunch.md", "path": ".claude/skills/model-check/conversations/archive/2026-11-20-1000-lunch.md",
     "archived": True, "title": "lunch", "topic": "", "summary": "",
     "date": "2026-11-20", "modified": 0, "readable": True, "oversized": False, "resumable": False,
     "reason": "Capture is from another harness, not Copilot; readable only."},
]


def _answer(route: Route, queries: List[str]) -> None:
    query = parse_qs(urlparse(route.request.url).query).get("q", [""])[0]
    queries.append(query)
    rows = [r for r in _ROWS if query.lower() in (r["title"] + r["summary"]).lower()]
    route.fulfill(status=200, content_type="application/json", body=json.dumps({
        "skill": "model-check", "source": "toolkit", "available": True, "conversations": rows,
        "total": len(rows), "truncated": False, "indexed": True}))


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
    surface(page, "team.history-sheet")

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

    # Rename keeps the sheet and reads the list again.
    before = len(queries)
    rows.first.locator(".action-row-kebab").click()
    open_row_menu(page).locator("[data-item=teamos-history-rename-btn]").click()
    dialog = page.locator("#confirmDialog")
    dialog.locator("#confirmDialogInput").fill("Quarter plan")
    dialog.locator("#confirmDialogOk").click()
    expect(page.locator("#toast")).to_contain_text("Renamed to 2026-12-02-0900-quarter-plan.md")
    assert renames[-1]["slug"] == "quarter-plan" and renames[-1]["source"] == "toolkit", renames
    expect(sheet).to_be_visible()
    assert len(queries) > before

    # Resume names the capture's file, never a session id, and the sheet closes over the session.
    rows.first.locator(".action-row-kebab").click()
    open_row_menu(page).locator("[data-item=teamos-history-resume-btn]").click()
    expect(page.locator("#toast")).to_contain_text("Reopened Forecast review")
    url, body = resumes[-1]
    assert url.endswith("/api/team-os/sources/toolkit/skills/model-check/conversations/resume"), url
    assert body["file"] == "2026-12-02-0900-forecast-review.md" and "sid" not in body, body
    expect(sheet).to_be_hidden()
