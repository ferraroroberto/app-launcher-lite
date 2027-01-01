"""The Team OS tab: skill rows (pinned first, then last launched, a running badge and the
Live now group), the launch model and switches, the weekly recap row, the read-only content
browser, two skill sources, a skill's conversation history and a ``.github/skills`` checkout.

Every Team OS route but the last check's is route-mocked with fictional data, so the test reads no
real team-os checkout and launches no session: the launch POSTs are captured
and answered with a detached session (which opens no terminal). The model
combo's options come from the real disposable config, whose Copilot model list
``fixtures/launch_target.py`` pins.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.pages import lazy_module_url, loopback
from tests.e2e.fixtures.sessions import auth_headers
from tests.e2e.fixtures.ui import open_row_menu
from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS, wait_until
from tests.e2e.team_os._github_skills import walk_github_skills
from tests.e2e.team_os._history import SWIPE, walk_history
from tests.e2e.team_os._two_sources import walk_two_sources

pytestmark = pytest.mark.smoke

_SKILLS = {"available": True, "team_os_dir": "C:/stub/team", "skills": [
    {"id": "weekly-plan", "name": "weekly-plan", "command": "weekly-plan",
     "description": "Plan the week from the backlog.", "skill_md": "x",
     "is_favorite": False, "last_launched": time.time() - 2 * 3600, "last_session": "gone"},
    {"id": "standup", "name": "standup", "command": "standup",
     "description": "Draft the daily standup.", "skill_md": "x",
     "is_favorite": True, "last_launched": None, "last_session": "resumable"},
]}
_RECAP = {"available": True, "ledger_exists": True, "age_days": 9.0, "staleness": "due",
          "proposal_pending": True, "proposal_name": "2026-01-14.md"}
_FILES = {"files": [
    {"path": ".claude/skills/standup/SKILL.md", "name": "SKILL.md", "category": "skill"},
    {"path": ".claude/skills/standup/conversations/2026-01-14-0900-monday.md",
     "name": "2026-01-14-0900-monday.md", "category": "conversations"},
]}
_DOC = {"path": "x", "name": "SKILL.md", "truncated": False,
        "content": "# Standup\n\nWhat moved **yesterday**, what moves today."}


def _json(body: dict):
    return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _mock(page: Page) -> list:
    """Serve the Team OS reads; return the launch bodies as they arrive."""
    launches: list = []

    def _launch(route: Route) -> None:
        launches.append((route.request.url, route.request.post_data_json))
        route.fulfill(json={"launched": "x", "session": {
            "session_id": "s-team", "kind": "remote", "name": "standup"}})

    page.route(re.compile(r".*/api/team-os/skills$"), _json(_SKILLS))
    page.route(re.compile(r".*/api/team-os/recap-status$"), _json(_RECAP))
    page.route(re.compile(r".*/api/team-os/skills/standup/files$"), _json(_FILES))
    page.route(re.compile(r".*/api/team-os/file\?.*$"), _json(_DOC))
    page.route(re.compile(r".*/api/team-os/(skills/[^/]+|recap)/launch$"), _launch)
    return launches


def _live_plan(team_os_dir: str) -> dict:
    """One live weekly-plan session in the Team OS folder: it earns the running badge and a Live now row."""
    return {"session_id": "s-plan", "kind": "remote", "agent": "copilot", "label": "",
            "project_dir": team_os_dir, "name": "weekly-plan", "flags": "",
            "started_at": int(time.time()) - 60, "alive": True, "rows": 40, "cols": 120,
            "live_title": "", "prompt_title": "plan Friday", "manual_title": "", "output_chars": 10,
            "board_column": "claude_turn", "board_status": "working", "board_age_seconds": 90}


def _mock_sessions(page: Page, team_os_dir: str) -> tuple:
    """One live session in the sessions list and in Live now; returns Live now's answer and the renames."""
    plan = _live_plan(team_os_dir)
    page.route(re.compile(r".*/api/claude-code/sessions$"), _json({"sessions": [plan]}))
    live = {"available": True, "sessions": [{**plan, "state": "running", "age_seconds": 90,
                                              "pin": None, "pin_unknown": False}]}
    page.route(re.compile(r".*/api/team-os/live$"), lambda route: route.fulfill(json=live))
    renames: list = []

    def _rename(route: Route) -> None:
        renames.append(route.request.post_data_json)
        route.fulfill(json={})

    page.route(re.compile(r".*/api/claude-code/sessions/s-plan/rename$"), _rename)
    return live, renames


_LIVE_ROWS = "#teamOsRunningList li.teamos-session-item"


def _live_row_swipes(page: Page, live: dict) -> None:
    """Left pins the saved conversation or says why it can't; right stops the session."""
    pins: list = []
    stops: list = []
    row = live["sessions"][0]

    def _pin(route: Route) -> None:
        pins.append(route.request.post_data_json)
        row["pin"] = {**row["pin"], "pinned": pins[-1]["pinned"]}
        route.fulfill(json={"ok": True})

    def _stop(route: Route) -> None:
        stops.append(route.request.url.rsplit("/", 2)[1])
        route.fulfill(json={"ok": True})

    page.route(re.compile(r".*/api/team-os/sources/.+/conversations/pin$"), _pin)
    page.route(re.compile(r".*/api/claude-code/sessions/s-plan/stop$"), _stop)
    name = page.locator("#teamOsRunningList .action-row-swipe-pane[data-side=trailing]")

    # Nothing saved yet: the pane says so and a full swipe commits nothing.
    assert page.evaluate(SWIPE, [_LIVE_ROWS, 0, -330]) == {"side": "trailing", "label": "Not saved yet"}
    page.locator("#teamOsLiveHead").click()
    row.update(pin={"source": "team-os", "skill": "weekly-plan", "file": "trip.md", "pinned": False},
               pin_unknown=False)
    page.locator("#tabTeamOS").click()
    expect(name).to_have_text("Pin")
    assert page.evaluate(SWIPE, [_LIVE_ROWS, 0, -330]) == {"side": "trailing", "label": "Pin"}
    wait_until(page, lambda: pins == [{"file": "trip.md", "pinned": True}], "the swiped pin")
    expect(name).to_have_text("Unpin")
    assert page.evaluate(SWIPE, [_LIVE_ROWS, 0, 330]) == {"side": "leading", "label": "Stop"}
    wait_until(page, lambda: stops == ["s-plan"], "the swiped stop")
    # A mouse never swipes: the kebab holds both actions (#1651).
    page.locator("#teamOsRunningList .action-row-kebab").first.click()
    menu = open_row_menu(page)
    expect(menu.locator("[data-item=teamos-live-pin]")).to_contain_text("Unpin")
    menu.locator("[data-item=teamos-live-stop]").click()
    wait_until(page, lambda: stops == ["s-plan", "s-plan"], "the stop from the menu")


def _walk_live_now(page: Page, live: dict, renames: list, running) -> None:
    """An unreadable host is said, never drawn as nothing running, and a row's kebab renames
    its session. Each visit of the tab reads at once."""
    group = page.locator("#teamOsRunning")
    live["available"] = False
    page.locator("#tabTeamOS").click()
    expect(page.locator("#teamOsLiveUnknown")).to_have_text("Couldn’t check for running sessions.")
    expect(group).to_be_visible()
    live["available"] = True
    page.locator("#tabTeamOS").click()
    expect(page.locator("#teamOsLiveUnknown")).to_be_hidden()
    _live_row_swipes(page, live)
    group.locator(".action-row-kebab").click()
    surface(page, "team.live-menu")
    open_row_menu(page).locator("[data-item=teamos-live-rename]").click()
    field = page.locator("#sessionRenameInput")
    expect(field).to_have_value("weekly-plan — plan Friday")
    field.fill("Friday plan")
    field.press("Enter")
    expect(page.locator("#sessionRenameDialog")).to_be_hidden()
    assert renames == [{"title": "Friday plan"}], renames
    _back_returns_to_the_opener(page, running)


def _back_to(page: Page, name: str, tab: str) -> None:
    back = page.locator("#terminalBack")
    expect(page.locator("#terminalOverlay")).to_be_visible(timeout=OVERLAY_OPEN_MS)
    expect(back).to_have_attribute("aria-label", f"Back to {name}")
    back.click()
    expect(page.locator("#terminalOverlay")).to_be_hidden()
    expect(page.locator(tab)).to_have_attribute("aria-selected", "true")


def _back_returns_to_the_opener(page: Page, running) -> None:
    """#1585, on the desktop window and the phone: Team comes back scrolled where it
    was, Code as itself, and a link straight to a session goes to Code although the
    page restored the Team tab."""
    size = page.viewport_size
    page.set_viewport_size({"width": size["width"], "height": 260})
    # The wide layout scrolls main.app, a phone the document.
    position = "window.scrollY + document.querySelector('main.app').scrollTop"
    row = running.locator(".action-row-main")
    page.evaluate("() => { window.scrollTo(0, 60); document.querySelector('main.app').scrollTop = 60; }")
    scrolled = page.evaluate(position)
    assert scrolled > 0
    row.evaluate("e => e.click()")  # a pointer click may scroll the row first
    _back_to(page, "Team", "#tabTeamOS")
    page.wait_for_function(f"y => Math.abs({position} - y) < 2", arg=scrolled)
    page.set_viewport_size(size)

    page.locator("#tabClaude").click()
    page.locator('#sessionsList li[data-session-id="s-plan"] .action-row-main').click()
    _back_to(page, "Code", "#tabClaude")

    page.locator("#tabTeamOS").click()
    origin = page.url.split("?")[0]
    page.goto(f"{origin}?session=s-plan", wait_until="domcontentloaded")
    _back_to(page, "Code", "#tabClaude")
    page.locator("#tabTeamOS").click()


def _expect_pins_and_running(page: Page, rows):
    """Pinned first, the other by last launch; only the skill with a live session wears the running
    badge, and Live now names the skill and the first words of the request. Returns that row."""
    expect(rows.locator(".action-row-title")).to_have_text(["standup", "weekly-plan"])
    expect(rows.first.locator(".action-row-fav")).to_have_attribute("aria-pressed", "true")
    expect(rows.last.locator(".action-row-fav")).to_have_attribute("aria-pressed", "false")
    expect(rows.first).not_to_contain_text("launched")
    expect(rows.last).to_contain_text("launched 2h ago")
    expect(page.locator("#teamOsList .avatar-badge[data-badge=alive]")).to_have_count(1)
    expect(rows.last.locator(".avatar-badge[data-badge=alive]")).to_have_count(1)
    running = page.locator("#teamOsRunningList .teamos-session-item")
    expect(running.locator(".action-row-title")).to_have_text("weekly-plan — plan Friday")
    return running


def _expect_resume_last(page: Page, rows, launches: list, model: str) -> None:
    """A skill whose last conversation is on this PC reopens it by the server's own record (the
    request names no id); one whose conversation is gone says so on its row and the item stays
    greyed, so nothing launches."""
    rows.first.locator(".action-row-kebab").click()
    open_row_menu(page).locator("[data-item=teamos-resume-last-btn]").click()
    expect(page.locator("#toast")).to_contain_text("Reopened the last conversation of standup")
    assert launches[-1][1] == {"mode": "remote", "model": model, "resume_last": True}, launches[-1][1]
    expect(rows.last).to_contain_text("last conversation gone from this PC")
    expect(rows.first).not_to_contain_text("last conversation gone")
    sent = len(launches)
    rows.last.locator(".action-row-kebab").click()
    gone = open_row_menu(page).locator("[data-item=teamos-resume-last-btn]")
    expect(gone).to_have_attribute("aria-disabled", "true")
    gone.click(force=True)  # Playwright skips an aria-disabled item; the tap must still launch nothing
    assert len(launches) == sent
    page.keyboard.press("Escape")


def _switch_detached_on(page: Page) -> None:
    """The switch sits in the model menu, and the closed pill then names it."""
    page.locator("#teamOsModelBtn").click()
    page.locator("#teamOsDetached").click()
    expect(page.locator("#teamOsDetached")).to_have_attribute("aria-checked", "true")
    expect(page.locator("#teamOsModelBtn")).to_have_attribute("data-note", "Detached")
    page.keyboard.press("Escape")


@pytest.mark.iphone
def test_team_os_lists_skills_launches_with_the_picked_model_and_reads_files(
    authed_page: Page, base_url: str, auth_token: str, tmp_path: Path
) -> None:
    page = authed_page
    launches = _mock(page)
    config = loopback("GET", base_url + "/api/config", headers=auth_headers(auth_token)).json()
    models = config["copilot"]["models_available"]
    live, renames = _mock_sessions(page, config["team_os_dir"])
    # The tab's code loads on its first visit: held here, the visit draws no
    # rows until it lands, then reads the skills itself.
    held: list = []
    code = lazy_module_url("team-os/team-os.js")
    page.route(code, lambda route: held.append(route))
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.locator("#tabTeamOS").click()

    rows = page.locator("#teamOsList li.teamos-item")
    expect(page.locator("#paneTeamOS")).to_be_visible()
    wait_until(page, lambda: bool(held), "the Team OS code request")
    expect(rows).to_have_count(0)
    for route in held:
        route.continue_()
    page.unroute(code)
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("Draft the daily standup.")
    running = _expect_pins_and_running(page, rows)
    surface(page, "team.running")
    expect(page.locator("#teamHeadStatus")).to_have_text("Recap due")

    # The model combo: Default (Copilot picks) plus the config's models.
    page.locator("#teamOsModelBtn").click()
    options = page.locator("#teamOsModelMenu [role=option]")
    expect(options).to_have_text(["Default", *models])
    surface(page, "team.model-menu")
    options.nth(1).click()
    expect(page.locator("#teamOsModelBtn")).to_have_text(models[0])

    # Detached on, so the answer opens no terminal; a row's tap launches.
    _switch_detached_on(page)
    rows.first.locator(".action-row-main").click()
    expect(page.locator("#toast")).to_contain_text(f"Launched standup ({models[0]}) (detached)")
    url, body = launches[-1]
    assert url.endswith("/api/team-os/skills/standup/launch"), url
    assert body == {"mode": "remote", "model": models[0], "resume": False}, body

    # The kebab's Pick a session… asks for Copilot's picker.
    rows.first.locator(".action-row-kebab").click()
    surface(page, "team.skill-menu")
    open_row_menu(page).locator("[data-item=teamos-pick-session-btn]").click()
    expect(page.locator("#toast")).to_contain_text("Opening Copilot’s session picker for standup")
    assert launches[-1][1]["resume"] is True

    _expect_resume_last(page, rows, launches, models[0])

    # The recap row: its chips name the exceptions, ▶ launches /weekly-recap.
    recap = page.locator("#teamOsRecapList .teamos-recap-item")
    expect(recap).to_contain_text("last run 9 days ago")
    expect(recap.locator(".teamos-recap-chip")).to_have_text(["due", "draft ready"])
    surface(page, "team.recap")
    page.locator("#teamOsRecapLaunch").click()
    expect(page.locator("#toast")).to_contain_text("Launched weekly recap")
    assert launches[-1][0].endswith("/api/team-os/recap/launch")

    # Read: the browser lists the files by category; a log opens with its
    # Rename and Delete, any other file reads only.
    rows.first.locator(".action-row-kebab").click()
    open_row_menu(page).locator("[data-item=teamos-browse-btn]").click()
    browser = page.locator("#teamOsBrowser")
    expect(browser).to_be_visible()
    expect(page.locator("#teamOsFileList .teamos-file-cat")).to_have_text(["Skill", "Conversations"])
    page.locator("#teamOsFileList .teamos-file-btn", has_text="SKILL.md").click()
    expect(page.locator("#teamOsFileContent h1")).to_have_text("Standup")
    expect(page.locator("#teamOsDocLinks")).to_be_hidden()
    page.locator("#teamOsDocDone").click()
    page.locator("#teamOsFileList .teamos-file-btn", has_text="monday").click()
    expect(page.locator("#teamOsDocLinks")).to_be_visible()
    page.locator("#teamOsDocDone").click()
    page.locator("#teamOsBrowserDone").click()
    expect(browser).to_be_hidden()

    _walk_live_now(page, live, renames, running)

    walk_two_sources(page, base_url)
    walk_history(page)
    walk_github_skills(page, base_url, auth_token, tmp_path)
