"""A checkout whose skills sit under ``.github/skills`` lists them in the Team OS tab.

Unlike the rest of the tab's test, the skill list here is the real server's read
of a temporary checkout, so the route mocks for it are lifted first.
"""

from __future__ import annotations

import re
from pathlib import Path

from playwright.sync_api import Page, expect

from tests.e2e.fixtures.pages import loopback
from tests.e2e.fixtures.sessions import auth_headers


def walk_github_skills(page: Page, base_url: str, auth_token: str, checkout: Path) -> None:
    skill = checkout / ".github" / "skills" / "garden-notes"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: garden-notes\ndescription: Notes from the garden.\n---\n", encoding="utf-8")
    headers = auth_headers(auth_token)
    before = loopback("GET", base_url + "/api/config", headers=headers).json()["team_os_dir"]

    def _point_at(folder: str) -> bool:
        return loopback("POST", base_url + "/api/settings/team-os-root", headers=headers,
                        json={"team_os_dir": folder}).ok

    assert _point_at(str(checkout))
    try:
        page.unroute(re.compile(r".*/api/team-os/skills$"))
        page.unroute(re.compile(r".*/api/team-os/recap-status$"))
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        page.locator("#tabTeamOS").click()
        expect(page.locator("#teamOsList .action-row-title")).to_have_text(["garden-notes"])
        expect(page.locator("#teamOsEmpty")).to_contain_text(".github/skills")
    finally:
        # The route takes an existing folder inside an approved root only, which the default may not be:
        # an empty one beside the checkout then leaves the tab disabled, as the default does.
        idle = checkout.parent / "idle-team-os"
        idle.mkdir(exist_ok=True)
        _point_at(before) or _point_at(str(idle))
