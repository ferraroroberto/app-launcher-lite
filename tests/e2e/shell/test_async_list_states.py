"""A failed read never leaves a blank pane (#1501, design.md "Async data").

Apps, Team OS's skills and the Board each declare their read through one
async-state block (async-state.js): a first read that fails shows the error
with one Retry instead of an empty list, Retry reads again, and a later read
that fails keeps the last good list under a stale line instead of blanking it.

Each source is served by a mutable route, so the test flips one read from
good to failing without touching the real server's data.
"""
from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.waits import flush_requests, wait_until

pytestmark = pytest.mark.smoke

_APPS = {"apps": [{"id": "demo-app", "name": "Demo app", "kind": "webapp",
                   "url": "https://127.0.0.1:9999/"}]}
_SKILLS = {"available": True, "skills": [{"id": "demo-skill", "name": "demo-skill", "description": ""}]}


def _recorded(page: Page, pattern: str, body: dict) -> list:
    """Serve `body` and record each call: a read that re-renders the list."""
    calls: list = []

    def _handle(route):
        calls.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(body))
    page.route(re.compile(pattern), _handle)
    return calls


def _flaky(page: Page, pattern: str, body: dict, current: dict, key: str,
           held: list | None = None) -> None:
    """Serve `body` while current[key] is true, a 500 while it is false; while
    it is "hold", park the read in `held` for the test to answer."""
    def _handle(route):
        if current[key] == "hold" and held is not None:
            held.append(route)
        elif current[key]:
            route.fulfill(status=200, content_type="application/json", body=_json.dumps(body))
        else:
            route.fulfill(status=500, content_type="application/json",
                          body='{"detail": "invented failure"}')
    page.route(re.compile(pattern), _handle)


_BOARD = {
    "columns": {"backlog": [], "claude_turn": [], "your_turn": [], "other": [], "done": []},
    "github": {"fetched_at": None, "error": None},
    "live_sessions": {"available": True, "error": None},
}


def _assert_apps_first_failure_shows_retry_and_a_later_one_keeps_the_list(
    page: Page, current: dict, git: list
) -> None:
    page.locator("#tabApps").click()
    state = page.locator("#appsState")
    expect(state).to_have_attribute("data-state", "error")
    expect(state.locator(".empty-state-message")).to_have_text("Could not load the apps.")
    # A failed read is not an empty registry: the true-empty block stays out,
    # also once another read has re-rendered the list.
    wait_until(page, lambda: len(git) > 0, "the git-status read")
    flush_requests(page)
    expect(page.locator("#appsEmpty")).to_be_hidden()
    retry = state.locator(".async-retry")
    expect(retry).to_have_text("Retry")

    current["apps"] = True
    retry.click()
    expect(state).to_be_hidden()
    expect(page.locator("#appsList li[data-id='demo-app']")).to_be_visible()

    # The 4 s poll fails from here on: the list stays, a stale line says so.
    current["apps"] = False
    expect(state).to_have_attribute("data-state", "stale", timeout=15_000)
    expect(state).to_have_text(re.compile(r"^Last updated \d\d:\d\d · live data unavailable$"))
    expect(page.locator("#appsList li[data-id='demo-app']")).to_be_visible()


def _assert_team_skills_first_failure_shows_retry_and_a_later_one_keeps_the_list(
    page: Page, current: dict, recaps: list
) -> None:
    """Team OS's skills: a failed first read is an error with Retry, never
    "no skills found"; a later failure keeps the list under a stale line."""
    page.locator("#tabTeamOS").click()
    state = page.locator("#teamOsState")
    expect(state).to_have_attribute("data-state", "error")
    expect(state.locator(".empty-state-message")).to_have_text("Could not load the skills.")
    # Not "no skills found" as well: the recap read that the tab's open also
    # starts re-renders the header, and a failed read is not an empty folder.
    wait_until(page, lambda: len(recaps) > 0, "the recap read")
    flush_requests(page)
    expect(page.locator("#teamOsEmpty")).to_be_hidden()
    current["skills"] = True
    state.locator(".async-retry").click()
    expect(state).to_be_hidden()
    expect(page.locator("#teamOsList li[data-id='demo-skill']")).to_be_visible()

    # Opening the tab again reads again; this read fails.
    current["skills"] = False
    page.locator("#tabTeamOS").click()
    expect(state).to_have_attribute("data-state", "stale")
    expect(page.locator("#teamOsList li[data-id='demo-skill']")).to_be_visible()


def _assert_board_first_failure_replaces_the_lanes_and_a_later_one_keeps_them(
    page: Page, current: dict, held: list
) -> None:
    """Formerly ``test_board_first_failure_replaces_the_lanes_and_a_later_one_keeps_them``."""
    # A first read still in flight is "Reading the Board…" in place of the
    # lanes: their counts are unread, never a row of zeros.
    current["board"] = "hold"
    page.locator("#tabBoard").click()
    state = page.locator("#boardFetchState")
    wait_until(page, lambda: len(held) >= 1, "the first Board read")
    expect(state).to_have_attribute("data-state", "loading")
    expect(page.locator("#boardColumns")).to_be_hidden()
    current["board"] = False
    held.pop(0).fulfill(status=500, content_type="application/json",
                        body='{"detail": "invented failure"}')
    expect(state).to_have_attribute("data-state", "error")
    expect(state.locator(".empty-state-message")).to_have_text("Could not load the Board.")
    expect(page.locator("#boardColumns")).to_be_hidden()

    current["board"] = True
    state.locator(".async-retry").click()
    expect(state).to_be_hidden()
    expect(page.locator("#boardColumns")).to_be_visible()

    # The 5 s poll fails from here on: the lanes stay under a stale line.
    current["board"] = False
    expect(state).to_have_attribute("data-state", "stale", timeout=15_000)
    expect(page.locator("#boardColumns")).to_be_visible()


def test_apps_team_and_board_first_failure_shows_retry_and_a_later_one_keeps_the_list(
    authed_page: Page, base_url: str
) -> None:
    """Each source on its own failing route, all three registered before one
    load; each starts failing, so whichever tab is opened first still sees
    its first read fail."""
    page = authed_page
    current = {"apps": False, "skills": False, "board": False}
    _flaky(page, r".*/api/apps$", _APPS, current, "apps")
    # The git-status refresh re-renders the Apps list (renderApps) on its own.
    git = _recorded(page, r".*/api/claude-code/git-status$", {"projects": []})
    _flaky(page, r".*/api/team-os/skills$", _SKILLS, current, "skills")
    recaps = _recorded(page, r".*/api/team-os/recap-status$", {"available": False})
    held: list = []
    _flaky(page, r".*/api/board(?:\?.*)?$", _BOARD, current, "board", held)
    page.route(re.compile(r".*/api/board/chief-plan$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body='{"state": "empty"}'))
    page.route(re.compile(r".*/api/board/github/refresh$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body='{}'))
    page.goto(f"{base_url}/", wait_until="domcontentloaded")

    _assert_apps_first_failure_shows_retry_and_a_later_one_keeps_the_list(page, current, git)
    _assert_team_skills_first_failure_shows_retry_and_a_later_one_keeps_the_list(
        page, current, recaps)
    _assert_board_first_failure_replaces_the_lanes_and_a_later_one_keeps_them(
        page, current, held)
