"""Two skill sources in the Team OS tab: one fold each, and a launch from the second with arguments.

Route-mocked with fictional data like the rest of the tab's test: the skills read answers two
groups, and the source-scoped launch POST is captured and answered with a detached session.
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, Route, expect

from tests.e2e.fixtures.ui import open_row_menu

TWO_SOURCES = {"available": True, "team_os_dir": "C:/stub/team", "skills": [], "groups": [
    {"source": "team-os", "label": "Team OS", "cwd": "C:/stub/team", "available": True, "skills": [
        {"id": "standup", "key": "standup", "name": "standup", "command": "standup",
         "description": "Draft the daily standup.", "skill_md": "x", "is_favorite": False,
         "last_launched": None}]},
    {"source": "toolkit", "label": "Toolkit", "cwd": "C:/stub/knowledge", "available": True, "skills": [
        {"id": "model-check", "key": "toolkit/model-check", "name": "model-check",
         "command": "model-check", "description": "Check a model against its rules.",
         "skill_md": "x", "is_favorite": False, "last_launched": None},
        {"id": "standup", "key": "toolkit/standup", "name": "standup", "command": "standup",
         "description": "Another standup.", "skill_md": "x", "is_favorite": False,
         "last_launched": None}]},
]}


def walk_two_sources(page: Page, base_url: str) -> None:
    """Two folds name their sources; a second-source skill launches with its source and arguments."""
    launches: list = []

    def _launch(route: Route) -> None:
        launches.append((route.request.url, route.request.post_data_json))
        route.fulfill(json={"launched": "model-check", "source": "toolkit", "session": {
            "session_id": "s-tool", "kind": "remote", "name": "model-check"}})

    page.route(re.compile(r".*/api/team-os/skills$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(TWO_SOURCES)))
    page.route(re.compile(r".*/api/team-os/sources/[^/]+/skills/[^/]+/launch$"), _launch)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.locator("#tabTeamOS").click()

    folds = page.locator("#teamOsList > details.list-fold")
    expect(folds).to_have_count(2)
    expect(folds.locator("summary")).to_have_text(["Team OS 1", "Toolkit 2"])
    toolkit = folds.nth(1).locator("li.teamos-item")
    expect(toolkit.locator(".action-row-title")).to_have_text(["model-check", "standup"])

    # Start with arguments: a symbol a shell reads is refused in the sheet, which stays open.
    toolkit.first.locator(".action-row-kebab").click()
    open_row_menu(page).locator("[data-item=teamos-start-args-btn]").click()
    sheet = page.locator("#confirmDialog")
    expect(sheet).to_be_visible()
    sheet.locator("#confirmDialogInput").fill("orders & calc")
    sheet.locator("#confirmDialogOk").click()
    expect(sheet.locator("#confirmDialogMessage")).to_contain_text("cannot contain &")
    assert not launches

    sheet.locator("#confirmDialogInput").fill("orders --depth 2")
    sheet.locator("#confirmDialogOk").click()
    expect(page.locator("#toast")).to_contain_text("Launched model-check with arguments")
    url, body = launches[-1]
    assert url.endswith("/api/team-os/sources/toolkit/skills/model-check/launch"), url
    assert body["args"] == "orders --depth 2" and body["resume"] is False, body

    # A plain tap launches bare, and a skill of the first source goes through its own source.
    folds.nth(0).locator(".action-row-main").first.click()
    expect(page.locator("#toast")).to_contain_text("Launched standup")
    url, body = launches[-1]
    assert url.endswith("/api/team-os/sources/team-os/skills/standup/launch"), url
    assert "args" not in body, body
