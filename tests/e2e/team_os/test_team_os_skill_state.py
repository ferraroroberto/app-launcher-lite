"""Team OS skill rows: pinned skills lead, then the most recently launched; a skill with a
live session shows its running mark and the Running card reopens that session.

Hermetic: the skills, the recap and the sessions poll are route-mocked before ``goto()``
(#510), with fictional skills; the sessions sit in the real disposable config's Team OS folder.
"""

from __future__ import annotations

import json
import re
import time

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.pages import loopback
from tests.e2e.fixtures.sessions import auth_headers
from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS

pytestmark = pytest.mark.smoke


def _skill(name: str, **extra) -> dict:
    return {"id": name, "name": name, "command": name, "description": f"The {name} skill.",
            "skill_md": "x", "is_favorite": False, "last_launched": None, **extra}


def _json(body: dict):
    return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def test_pinned_then_recent_order_launched_text_and_running_sessions(
    authed_page: Page, base_url: str, auth_token: str
) -> None:
    page = authed_page
    team_dir = loopback("GET", base_url + "/api/config", headers=auth_headers(auth_token)).json()["team_os_dir"]
    now = time.time()
    skills = {"available": True, "team_os_dir": team_dir, "skills": [
        _skill("alpha", last_launched=now - 2 * 3600),
        _skill("beta", is_favorite=True),
        _skill("gamma", last_launched=now - 5 * 60),
    ]}
    session = {"session_id": "s-gamma", "kind": "remote", "agent": "copilot", "label": "",
               "project_dir": team_dir, "name": "gamma", "flags": "", "started_at": int(now) - 60,
               "alive": True, "rows": 40, "cols": 120, "live_title": "", "prompt_title": "plan the week",
               "manual_title": "", "output_chars": 10, "board_column": "your_turn",
               "board_status": "working", "board_age_seconds": 90}
    page.route(re.compile(r".*/api/team-os/skills$"), _json(skills))
    page.route(re.compile(r".*/api/team-os/recap-status$"), _json({"available": False}))
    page.route(re.compile(r".*/api/claude-code/sessions$"), _json({"sessions": [session]}))
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.locator("#tabTeamOS").click()

    rows = page.locator("#teamOsList li.teamos-item")
    # Pinned first, then by last launch (not A to Z), each with how long ago.
    expect(rows.locator(".action-row-title")).to_have_text(["beta", "gamma", "alpha"])
    expect(rows.nth(0).locator(".action-row-fav")).to_have_attribute("aria-pressed", "true")
    expect(rows.nth(1).locator(".action-row-fav")).to_have_attribute("aria-pressed", "false")
    expect(rows.nth(1)).to_contain_text("launched 5m ago")
    expect(rows.nth(2)).to_contain_text("launched 2h ago")
    expect(rows.nth(0)).not_to_contain_text("launched")

    # Only the skill with a live session shows the green running badge.
    expect(page.locator("#teamOsList .avatar-badge[data-badge=alive]")).to_have_count(1)
    expect(rows.nth(1).locator(".avatar-badge[data-badge=alive]")).to_have_count(1)

    # The Running card names the skill and the first words of the request; a tap reopens it.
    running = page.locator("#teamOsRunningList .teamos-session-item")
    expect(running).to_have_count(1)
    expect(running.locator(".action-row-title")).to_have_text("gamma — plan the week")
    expect(running.locator(".action-row-meta")).to_contain_text("working")
    running.locator(".action-row-main").click()
    expect(page.locator("#terminalOverlay")).to_be_visible(timeout=OVERLAY_OPEN_MS)
