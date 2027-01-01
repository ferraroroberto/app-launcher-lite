"""The screenshot baseline's capture: the five tabs (Team OS also with a second skill source), Settings and its Coding agent sheet, plus a
sent HTML document's card and viewer, at phone and desktop, light and dark.

`scripts/shot_baseline.py` compares what this writes under `tests/e2e/shots`
with the committed PNGs, so a move-only refactor proves it changed no pixel.
Every fetch that carries data, a clock or a build identity is route-mocked
with fictional values, so a shot never shows this machine's apps, jobs,
sessions or folders, and two runs of one commit write the same pixels.
Chromium only: unmarked tests are not run on WebKit/iPhone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e._shot import PINNED_NOW, shot, variant_page, variants
from tests.e2e.fixtures.ui import (
    open_row_menu,
    open_session_row,
    open_settings,
    open_settings_sheet,
    stub_session_mirror,
)

pytestmark = pytest.mark.smoke

SHOTS_DIR = Path(__file__).resolve().parent.parent / "shots"
NOW = int(PINNED_NOW.timestamp())
STAMP = "2026-01-15T08:50:00Z"


def _job(job_id: str, name: str, **extra) -> dict:
    job = {
        "id": job_id, "name": name, "target_kind": "python", "schedule_chip": "daily 03:00",
        "next_run": "tomorrow 03:00", "next_run_epoch": NOW + 6 * 3600, "running": False,
        "stuck": False, "paused": False, "confirm": False, "params": [],
        "schedule": {"type": "daily", "at": "03:00"},
        "stats": {"last7": [{"run_id": f"h{i}", "status": "success", "outcome": "success"} for i in range(7)]},
    }
    return {**job, **extra}


def _app(app_id: str, name: str, kind: str, **extra) -> dict:
    return {"id": app_id, "name": name, "kind": kind, "bat_path": f"C:\\stub\\{app_id}\\run.bat",
            "added_at": "2026-01-01T00:00:00", "autostart": False, **extra}


def _skill(name: str, **extra) -> dict:
    return {"id": name, "name": name, "command": name, "description": "A fictional skill.", "skill_md": "x",
            "is_favorite": False, "last_launched": None, **extra}


_SESSIONS = [
    {"session_id": f"s-{name}", "kind": "pty", "agent": "copilot", "label": "", "project_dir": f"C:/stub/{name}",
     "name": name, "flags": "", "started_at": NOW - started, "alive": True, "rows": 40, "cols": 120,
     "live_title": "", "prompt_title": f"{name} title", "manual_title": "", "output_chars": 10,
     "board_column": column, "board_status": status}
    for name, started, column, status in (
        ("alpha", 600, "claude_turn", "working"), ("beta", 3600, "your_turn", "awaiting-decision"))
]

_BOARD = {
    "generated_at": STAMP,
    "columns": {
        "backlog": [{"kind": "issue", "repo": "demo-project", "number": 12, "title": "A synthetic queued item",
                     "url": "https://example.invalid/12", "updated_at": STAMP, "labels": ["enhancement"]}],
        "claude_turn": [{"session_id": "s-alpha", "kind": "pty", "agent": "copilot", "project_dir": "C:/stub/alpha",
                         "name": "alpha", "alive": True, "started_at": STAMP, "live_title": "a fictional task",
                         "prompt_title": "", "project": "alpha", "status": "working", "age_seconds": 240}],
        "your_turn": [{"session_id": "s-beta", "kind": "pty", "agent": "copilot", "project_dir": "C:/stub/beta",
                       "name": "beta", "alive": True, "started_at": STAMP, "live_title": "a fictional question",
                       "prompt_title": "", "project": "beta", "status": "awaiting-decision", "age_seconds": 720,
                       "summary": {"ref": None, "tone": "stopped", "mr": None, "line": "Waiting for your answer",
                                   "needs": "Which database should this fictional lane use for its notes?"}}],
        "other": [{"kind": "pr", "repo": "demo-project", "number": 15, "title": "A synthetic merge request",
                   "url": "https://example.invalid/15", "updated_at": STAMP, "is_draft": False}],
        "done": [{"kind": "issue", "repo": "demo-project", "number": 11, "title": "A synthetic finished item",
                  "url": "https://example.invalid/11", "updated_at": STAMP, "state": "closed", "labels": []}],
    },
    "github": {"fetched_at": STAMP, "error": None},
    "sessions_state": {"available": True, "stale": False, "updated_at": STAMP},
}

_SKILLS = {"available": True, "team_os_dir": "C:/stub/team", "skills": [
    _skill("reading-list", last_launched=NOW - 3 * 3600),
    _skill("garden-notes", is_favorite=True, last_launched=NOW - 2 * 86400),
    _skill("seed-planner")]}
#: The Team OS tab with a second skill source: one fold each, the first source's skills as in _SKILLS.
_TWO_SOURCES = {"available": True, "team_os_dir": "C:/stub/team", "skills": _SKILLS["skills"], "groups": [
    {"source": "team-os", "label": "Team OS", "cwd": "C:/stub/team", "available": True,
     "skills": [{**skill, "key": skill["id"]} for skill in _SKILLS["skills"]]},
    {"source": "toolkit", "label": "Toolkit", "cwd": "C:/stub/knowledge", "available": True, "skills": [
        {**_skill("model-check", last_launched=NOW - 5 * 3600), "key": "toolkit/model-check"},
        {**_skill("rules-audit"), "key": "toolkit/rules-audit"}]}]}
_APPS = {"scan_root": "C:\\stub", "apps": [
    _app("alpha-dash", "Alpha Dashboard", "streamlit"), _app("beta-web", "Beta Web", "webapp"),
    _app("gamma-tunnel", "Gamma Tunnel", "tunnel", tunnel_url="https://gamma.example.invalid/", health="up"),
    _app("omega-tray", "Omega Tray", "tray", autostart=True)]}


_JOBS = {"jobs": [
    _job("ledger", "Ledger reconciliation"),
    _job("mailbox", "Mailbox sweep", schedule_chip="every 15 min", next_run_epoch=NOW + 300),
    _job("planner", "Planner sync", paused=True)]}

#: endpoint pattern -> body; every fetch the five tabs make that is not static.
_MOCKS = {
    r"/api/version": {"git_sha": "0000000", "built_at": "2026-01-15 08:00"},
    r"/api/system/load": {"level": "normal", "reason": None, "cores": 8, "top": [],
                          "cpu": {"state": "ok", "percent": 12, "owners": [
                              {"id": "lane", "percent": 6}, {"id": "job", "percent": 1},
                              {"id": "app", "percent": 3}, {"id": "other", "percent": 2},
                              {"id": "idle", "percent": 88}]},
                          "memory": {"used_bytes": 8 * 1024**3, "total_bytes": 32 * 1024**3, "percent": 25.0},
                          "age_seconds": 1.0,
                          "launcher": {"level": "ok", "why": None, "session_host": {"state": "ok"},
                                       "restart": {"state": "none"}, "doorbell": {"state": "off"}}},
    r"/api/claude-code/sessions": {"sessions": _SESSIONS},
    r"/api/claude-code/git-status": {"projects": []},
    r"/api/apps": _APPS,
    r"/api/apps/running": {"running": []},
    r"/api/ports/probe": {"listeners": []},
    r"/api/jobs": _JOBS,
    r"/api/jobs/agenda": {"days": 7, "generated_epoch": NOW, "occurrences": [
        {"job_id": "ledger", "name": "Ledger reconciliation", "fire_epoch": NOW + 6 * 3600,
         "cadence": "daily 03:00"}], "frequent": []},
    r"/api/team-os/skills": _SKILLS,
    r"/api/team-os/recap-status": {"available": True, "ledger_exists": True, "age_days": 3.0,
                                   "staleness": "fresh", "proposal_pending": False, "proposal_name": None},
    r"/api/board": _BOARD,
    r"/api/board/chief-plan": {"state": "empty"},
    r"/api/board/github/refresh": {"fetched_at": STAMP, "error": None},
    r"/api/usage/events": {},
    r"/api/schema": {"databases": [{"id": "jobs", "label": "Job runs", "state": "ok", "tables": [], "links": []}]},
    r"/api/copilot-usage": {"state": "ok", "used_credits": 120.0, "today_credits": 6.0, "used_pct": 40.0,
                            "allowance": 300, "pace_pct": 70.0, "cycle_start": "2026-01-01T00:00:00+00:00",
                            "reset_at": "2026-02-01T00:00:00+00:00", "source": "a fictional log",
                            "scope": "this machine", "reason": ""},
    # The build readout's restart sheet: answered, the readout gains its underline.
    # The built-in documents are listed on every install, with ages read off
    # this checkout's files, so the capture pins the list to none.
    r"/api/documents": {"documents": []},
    r"/api/restart": {"targets": [{"id": "app", "label": "Restart app", "warning": ""}], "last": None},
}

#: tab button -> the first row that proves the tab rendered its fixture.
_TABS = {
    "code": ("#tabClaude", "#sessionsList li"),
    "apps": ("#tabApps", "#appsList li.action-row"),
    "jobs": ("#tabJobs", "#jobsList li.job-row"),
    "team-os": ("#tabTeamOS", "#teamOsList li.action-row"),
    "board": ("#tabBoard", "#boardColumns .board-card"),
}


def _json_route(body: dict):
    return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _mock_data(page: Page) -> None:
    for pattern, body in _MOCKS.items():
        page.route(re.compile(rf".*{pattern}(\?.*)?$"), _json_route(body))


def _goto(page: Page, base_url: str) -> None:
    """Boot the page and wait for the build readout's restart wiring, which
    lands after first paint and would otherwise race the capture.

    The readout's dotted underline rasterises its dots a little differently
    from run to run (the glyphs above it do not move), so the capture draws
    it solid: still visibly tappable, and the same pixels every run.
    """
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    expect(page.locator("#buildReadout")).to_have_attribute("role", "button")
    page.add_style_tag(content=".page-foot-restart { text-decoration-style: solid; }")


_HISTORY = {"available": True, "total": 3, "truncated": False, "indexed": True, "conversations": [
    {"file": f"2026-01-1{day}-0900-{name}.md", "path": f"stub/{name}.md", "title": title, "summary": summary,
     "date": f"2026-01-1{day}", "archived": False, "resumable": True, "reason": "", "live": live, "pinned": False}
    for day, name, title, summary, live in (
        (4, "beds", "Plan the beds", "Which crops go in the north bed, and when to sow them.", "running"),
        (2, "seeds", "Seed order", "A short list for the spring order.", "waiting"),
        (1, "compost", "Compost notes", "", "unknown"))]}


def _shoot_history(page: Page, slug: str) -> None:
    """A skill's history sheet, then with its last conversation pinned."""
    listing = re.compile(r".*/api/team-os/sources/[^/]*/skills/[^/]+/conversations(\?.*)?$")
    page.route(listing, _json_route(_HISTORY))
    page.locator("#teamOsList li.action-row .action-row-kebab").first.click()
    open_row_menu(page).locator("[data-item=teamos-history-btn]").click()
    expect(page.locator("#teamOsHistory .teamos-history-item")).to_have_count(3)
    shot(page, SHOTS_DIR / f"team-history-{slug}.png")
    rows = [dict(row, pinned=row["title"] == "Compost notes") for row in _HISTORY["conversations"]]
    page.route(listing, _json_route(dict(_HISTORY, conversations=rows)))
    page.locator("#teamOsHistory input[type=search]").fill("o")
    expect(page.locator("#teamOsHistory .teamos-history-subhead")).to_have_text(["Pinned", "Recent"])
    page.locator("#teamOsHistory input[type=search]").fill("")
    page.locator("#teamOsHistory input[type=search]").blur()
    shot(page, SHOTS_DIR / f"team-history-pinned-{slug}.png")
    page.locator("#teamOsHistory .detail-save-btn").click()


def _shoot_two_sources(page: Page, slug: str) -> None:
    """The same tab once a second source is saved, read again as a tap on the tab does."""
    page.route(re.compile(r".*/api/team-os/skills(\?.*)?$"), _json_route(_TWO_SOURCES))
    page.locator("#tabTeamOS").click()
    expect(page.locator("#teamOsList > details.list-fold")).to_have_count(2)
    expect(page.locator("#teamOsList li.action-row")).to_have_count(5)
    shot(page, SHOTS_DIR / f"team-os-two-sources-{slug}.png")


@pytest.mark.parametrize("name", _TABS)
def test_tab_shots(browser: Browser, base_url: str, name: str) -> None:
    tab, ready = _TABS[name]
    for variant in variants():
        with variant_page(browser, variant) as page:
            page.add_init_script(f"localStorage.setItem('app-launcher.theme', '{variant.theme}');")
            _mock_data(page)
            _goto(page, base_url)
            page.locator(tab).click()
            expect(page.locator(ready).first).to_be_visible()
            shot(page, SHOTS_DIR / f"{name}-{variant.slug}.png")
            if name == "team-os":
                _shoot_history(page, variant.slug)
                _shoot_two_sources(page, variant.slug)


_REPORT_HTML = (
    "<!doctype html><html><head><style>"
    "body{font:15px/1.5 system-ui,sans-serif;margin:24px;color:#1f2328}"
    "h1{font-size:22px;margin:0 0 8px}table{border-collapse:collapse;margin-top:12px}"
    "td,th{border:1px solid #d1d9e0;padding:4px 10px;text-align:left}"
    "</style></head><body><h1>Garden plan</h1>"
    "<p>A fictional report: what grows where this season.</p>"
    "<table><tr><th>Bed</th><th>Crop</th></tr><tr><td>North</td><td>Beans</td></tr>"
    "<tr><td>South</td><td>Tomatoes</td></tr></table></body></html>"
)
_REPORT_ID = "0" * 31 + "1"
_CHAT = {
    "available": True, "source": "copilot", "reason": None, "session_id": "s-alpha",
    "next_cursor": None, "tail": None, "size": 10,
    "entries": [
        {"kind": "user", "timestamp": STAMP, "offset": 0, "text": "Send me the garden plan.",
         "truncated": False, "sidechain": False},
        {"kind": "assistant", "timestamp": "2026-01-15T08:50:20Z", "offset": 5, "text": "Here it is.",
         "truncated": False, "sidechain": False},
    ],
    "outbox_rev": 1,
    "outbox": [{"id": _REPORT_ID, "name": "garden-plan.html", "caption": "", "kind": "html",
                "media": "text/html; charset=utf-8", "size": len(_REPORT_HTML),
                "timestamp": "2026-01-15T08:50:10Z"}],
}


def test_html_viewer_shots(browser: Browser, base_url: str) -> None:
    """A sent HTML document's card in the Chat pane, then its viewer open."""
    for variant in variants():
        with variant_page(browser, variant) as page:
            page.add_init_script(f"localStorage.setItem('app-launcher.theme', '{variant.theme}');")
            _mock_data(page)
            base = r".*/api/claude-code/sessions/s-alpha"
            page.route(re.compile(base + r"/transcript(\?.*)?$"), _json_route(_CHAT))
            page.route(re.compile(base + r"/outbox/[0-9a-f]+$"), lambda route: route.fulfill(
                status=200, content_type="text/html; charset=utf-8", body=_REPORT_HTML))
            stub_session_mirror(page)
            _goto(page, base_url)
            open_session_row(page, page.locator('#sessionsList li[data-session-id="s-alpha"]'), mode="chat")
            card = page.locator("#transcriptList .tr-file-card[data-kind='html']")
            expect(card.locator("iframe").content_frame.locator("h1")).to_have_text("Garden plan")
            shot(page, SHOTS_DIR / f"chat-html-{variant.slug}.png")
            card.locator(".tr-file-html-open").click()
            expect(page.locator("#htmlViewer iframe").content_frame.locator("h1")).to_have_text("Garden plan")
            shot(page, SHOTS_DIR / f"html-viewer-{variant.slug}.png")


_COPILOT = {"skip_permissions": False, "models_available": ["model-alpha", "model-beta"],
            "model": "model-alpha", "autopilot": False, "remote_session": True,
            "remote_cli_state": True, "context": "long_context",
            "contexts_available": ["", "default", "long_context"], "effort": "high",
            "efforts_available": ["", "low", "medium", "high"],
            "computed_flags": "--model model-alpha --effort high --context long_context"}
_CONFIG = {"projects_dir": "C:/stub/projects", "projects_ignore": [], "apps_scan_root": "C:/stub",
           "team_os_dir": "C:/stub/team", "fleet_config_dir": "C:/stub/fleet", "outbox_scratch_roots": [],
           "coding_hidden_agents": [], "coding_favorite_agent": "copilot",
           "gitlab_group": "demo-group", "gitlab_host": "", "copilot": _COPILOT,
           "chief_model": "", "chief_worker_cap": 2, "terminal_history_lines": 5000, "large_upload_max_mb": 50}


def test_settings_shots(browser: Browser, base_url: str) -> None:
    """Settings scrolled to its Board group, then its Coding agent sheet."""
    for variant in variants():
        with variant_page(browser, variant) as page:
            page.add_init_script(f"localStorage.setItem('app-launcher.theme', '{variant.theme}');")
            _mock_data(page)
            page.route(re.compile(r".*/api/config$"), _json_route(_CONFIG))
            page.route(re.compile(r".*/api/desktop-session$"), _json_route(
                {"state": "local", "this_pc": True}))
            _goto(page, base_url)
            page.locator("#tabClaude").click()
            open_settings(page)
            row = page.locator('#paneSettings [data-sheet="gitlabSheet"]')
            expect(row.locator(".settings-row-value")).to_have_text("demo-group")
            row.scroll_into_view_if_needed()
            shot(page, SHOTS_DIR / f"settings-{variant.slug}.png")
            open_settings_sheet(page, "copilotSheet")
            expect(page.locator("#copilotFlagsPreview")).to_contain_text("model-alpha")
            shot(page, SHOTS_DIR / f"settings-copilot-{variant.slug}.png")
