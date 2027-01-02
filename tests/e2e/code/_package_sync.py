"""The Packages card's browser check, run from the Sync all test's page (the same mocked Code tab).

The card lists each pinning repo; Update opens the plan, one confirm starts the run, the
sheet counts it, closing the sheet leaves the count in the card's heading, and the end brings a
totals toast whose Report reopens the summary. Every endpoint is mocked with fictional repos.
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e._surface import surface
from tests.e2e.fixtures.waits import stable_eval, wait_until

_IDLE = {"run": 0, "state": "idle", "done": 0, "total": None, "current": None, "results": [], "error": None,
         "started_at": None, "finished_at": None}
def _behind(repo: str, package: str) -> dict:
    return {"id": repo, "name": repo, "package": package, "pinned": "1.0.0", "latest": "1.1.0", "state": "behind",
            "part": "minor", "settings_error": None, "source_error": None, "revert_to": None, "mr": {"state": "none"},
            "forge": "gitlab"}


# alpha-site pins both packages, gamma-lab is already current and epsilon-box is skipped by the run.
_ROWS = [
    _behind("alpha-site", "fleet-helpers"),
    {"id": "alpha-site", "name": "alpha-site", "package": "fleet-ratchets", "pinned": "1.0.0", "latest": "1.1.0",
     "state": "behind", "part": "minor", "settings_error": None, "source_error": None,
     "revert_to": None, "mr": {"state": "none"}, "forge": "gitlab"},
    {"id": "beta-tools", "name": "beta-tools", "package": "fleet-ratchets", "pinned": "0.9.0", "latest": "1.1.0",
     "state": "behind", "part": "major", "settings_error": None, "source_error": None,
     "revert_to": "0.8.0", "mr": {"state": "none"}, "forge": "gitlab"},
    _behind("delta-kit", "fleet-ratchets"),
    _behind("epsilon-box", "fleet-ratchets"),
    {"id": "gamma-lab", "name": "gamma-lab", "package": "fleet-ratchets", "pinned": "1.1.0", "latest": "1.1.0",
     "state": "current", "part": "", "settings_error": None, "source_error": None,
     "revert_to": None, "mr": {"state": "none"}, "forge": "gitlab",
     # Pinned on the latest release, its app still on the one before: never "up to date".
     "live": {"state": "behind", "pin": "1.1.0", "installed": "1.0.0", "served": "abc1234", "running": True,
              "why": "1.0.0 is installed, 1.1.0 is pinned"},
     "clears": "install requirements.txt into its .venv, then restart its app to go live"},
]
_ORIGIN = {"source": "GitLab package registry", "source_note": "but the pin line names: GitHub release",
           "pin_file": "requirements.txt", "pin_line": 7, "installed": "1.0.0", "installed_why": "",
           "clears": "bump the pin to 1.1.0 (press Update)"}
_ROWS = [{**_ORIGIN, **r} for r in _ROWS]
# Repos from other sources: listed as state, never counted as a move.
_STATE_ROWS = [
    {**_ORIGIN, **_behind("hub-app", "fleet-helpers"), "forge": "github", "source": "GitHub release",
     "source_note": "", "clears": "bump the pin to 1.1.0 (in the repo, then pull it)"},
    {**_ORIGIN, **_behind("hub-app", "fleet-ratchets"), "forge": "github", "pinned": "1.1.0", "state": "current",
     "source": "GitHub release", "source_note": "", "installed": "", "installed_why": "no .venv", "clears": ""},
    {**_ORIGIN, **_behind("loose-app", "fleet-ratchets"), "forge": "unknown"},
]
_ITEMS = [{"id": r["id"], "name": r["name"], "package": r["package"], "from": r["pinned"], "to": None} for r in _ROWS]


def _label(repo: str, package: str, before: str = "1.0.0") -> str:
    return f"{repo}\u00a0· {package}\u00a0· {before}\u00a0→\u00a01.1.0"


_PACKAGES = [{"name": name, "latest": "1.1.0", "error": None, "repos": 1, "host": "GitHub"}
             for name in ("fleet-helpers", "fleet-ratchets")]
_RESULTS = [
    {"id": "alpha-site", "name": "alpha-site", "from": "1.0.0", "to": "1.1.0", "outcome": "merged",
     "reason": "merged and pushed to its origin; it is running (python) on the old version",
     "package": "fleet-helpers", "restart": "tray"},
    {"id": "beta-tools", "name": "beta-tools", "from": "0.9.0", "to": "1.1.0", "outcome": "failed", "gate_failed": True,
     "reason": "the ratchets failed at: security ratchet: FAIL (security baseline)", "package": "fleet-ratchets",
     "checks": ["security ratchet: FAIL (security baseline)", "src/app.py:12 [secret]"],
     "fix_prompt": "Fix the gate on a package bump in beta-tools."},
    {"id": "gamma-lab", "name": "gamma-lab", "from": "1.1.0", "to": "1.1.0", "outcome": "current",
     "reason": "already on 1.1.0", "package": "fleet-ratchets"},
    {"id": "alpha-site", "name": "alpha-site", "from": "1.0.0", "to": "1.1.0", "outcome": "unknown",
     "reason": "the ratchets gave no result: timed out after 60 min (run twice)", "package": "fleet-ratchets", "checks": [],
     "branch": "package-sync/x",
     "next_step": "press Update again when the computer is quiet", "fix_prompt": "Settle it."},
    {"id": "epsilon-box", "name": "epsilon-box", "from": "1.0.0", "to": "1.1.0", "outcome": "skipped",
     "reason": "busy: a session in it is mid-turn", "package": "fleet-ratchets"},
    {"id": "delta-kit", "name": "delta-kit", "from": "1.0.0", "to": "1.1.0", "outcome": "failed",
     "reason": "the gate failed (exit 1)", "package": "fleet-ratchets", "checks": [], "fix_prompt": "Fix it."},
]


def _check_report(sheet) -> None:
    # One repo with both packages reads apart in the totals and in the rows.
    expect(sheet.locator('#packageSyncSummary li[data-step="unknown"]')).to_contain_text("alpha-site (fleet-ratchets 1.0.0 → 1.1.0)")
    expect(sheet.locator('#packageSyncSummary li[data-step="merged"]')).to_contain_text("alpha-site (fleet-helpers 1.0.0 → 1.1.0)")
    expect(sheet.locator("#packageSyncIntro")).to_have_text((
        "Done: 4 package moves in 3 repos. A move is one package in one repo, so a repo pinning both counts twice."))
    # What changed nothing is apart, each with its reason.
    expect(sheet.locator("#packageSyncSheetInHead")).to_have_text("In this update · 4 package moves")
    expect(sheet.locator("#packageSyncSheetIn > li")).to_have_count(4)
    expect(sheet.locator("#packageSyncSheetOutHead")).to_have_text("Not in this update · 2 repo rows")
    outside = sheet.locator("#packageSyncSheetOut > li")
    expect(outside.filter(has_text="gamma-lab")).to_contain_text("already on 1.1.0")
    expect(outside.filter(has_text="epsilon-box")).to_contain_text("busy: a session in it is mid-turn")
    unknown = sheet.locator('#packageSyncSheetIn > li[data-step="unknown"]')
    expect(unknown).to_contain_text("timed out after 60 min")
    expect(unknown).to_contain_text("Next: press Update again")
    expect(unknown.get_by_role("button", name="Copy fix prompt")).to_be_visible()
    expect(unknown.get_by_role("button", name="Send to chief")).to_be_enabled()


def _check_retry_skipped(page: Page, sheet, progress, running, answer) -> None:
    # The skipped pair is offered again; once nothing is skipped the same button closes the sheet.
    retried = []
    settled = {**progress["now"], "results": [r for r in _RESULTS if r["outcome"] != "skipped"]}
    page.route("**/api/package-sync/retry-skipped", lambda route: retried.append(1) or answer(running)(route))
    progress["now"] = settled
    sheet.get_by_role("button", name="Retry skipped (1)").click()
    expect(sheet.locator("#packageSyncConfirm")).to_have_text("Updating…")
    _fake_clock.jump_interval(page, 1000, "package-sync-progress")
    assert retried == [1]
    sheet.get_by_role("button", name="Close", exact=True).last.click()
    expect(sheet).not_to_be_visible()


def _check_refresh_toast(page: Page, card, answer) -> None:
    # The toast is up while the read is held, then says how it ended: failed, then what it found.
    held: list = []
    url = re.compile(r".*/api/package-sync\?refresh=1$")
    page.route(url, lambda route: held.append(route))
    toast = page.locator("#toast")
    button = card.locator("#packageSyncRefresh")
    for reply, said in (
        (lambda route: route.fulfill(status=500, content_type="application/json", body='{"detail": "no network"}'),
         "Refresh failed: no network"),
        (answer({"packages": _PACKAGES, "repos": _ROWS, "run": _IDLE}), "Refreshed: 1 not confirmed live, 5 behind"),
    ):
        button.click()
        expect(toast).to_have_text("Refreshing state…")
        expect(button).to_be_disabled()
        wait_until(page, lambda: bool(held), "the refresh read")
        reply(held.pop())
        expect(toast).to_have_text(said)
        expect(button).to_be_enabled()
    page.unroute(url)


def _check_one_row(page: Page, card) -> None:
    # One row's update asks once, then posts only its own pair; a refusal is said out loud.
    sent = []

    def refuse(route):
        sent.append(route.request.post_data_json)
        route.fulfill(status=409, content_type="application/json", body='{"detail": "an update is already running"}')

    page.route("**/api/package-sync/run", refuse)
    card.get_by_role("button", name="Update fleet-ratchets in beta-tools to 1.1.0").click()
    assert sent == []
    page.get_by_role("button", name="Update", exact=True).click()
    expect(page.locator("#toast")).to_contain_text("Update did not start: an update is already running")
    assert sent == [{"pairs": [{"id": "beta-tools", "package": "fleet-ratchets"}]}]
    # Only this mock: dropping every handler would send the full run to the server for real.
    page.unroute("**/api/package-sync/run", refuse)


def _check_closed_run(page: Page, card, sheet, progress, running) -> None:
    # Closed, the run goes on and the card's heading counts it.
    sheet.locator(".detail-close").click()
    # A skip leaves the update, so the count and its section drop together.
    skip = next(r for r in _RESULTS if r["outcome"] == "skipped")
    progress["now"] = {**running, "done": 2, "current": _label("beta-tools", "fleet-ratchets", "0.9.0"),
                       "results": [_RESULTS[0], skip]}
    _fake_clock.jump_interval(page, 1000, "package-sync-progress")
    expect(card.locator("#packageSyncMeta")).to_have_text("Updating 2 of 4 moves")
    expect(card.locator("#packageSyncList > li")).to_have_count(4)
    merged = card.locator("#packageSyncList > li").filter(has_text="fleet-helpers")
    expect(merged).to_contain_text("updated")
    expect(merged).not_to_contain_text("behind")
    skipped = card.locator("#packageSyncOut > li").filter(has_text="epsilon-box")
    expect(skipped).to_contain_text("skipped: busy")
    # Its reason wraps; cut to one line it would not say why.
    expect(skipped.locator(".action-row-meta-text")).to_have_css("white-space", "normal")
    # Another row's update is refused while this run goes on, never queued.
    card.get_by_role("button", name="Update fleet-ratchets in delta-kit to 1.1.0").click()
    expect(page.locator("#toast")).to_have_text("An update is already running; wait for it to finish")


def _check_offers(page: Page, sheet, answer) -> None:
    # A failed row folds its checks and hands the fix off; it stays sent once sent.
    failed = sheet.locator('#packageSyncSheetIn > li[data-step="failed"]').filter(has_text="beta-tools")
    expect(sheet.locator('#packageSyncSheetIn > li').filter(has_text="delta-kit")).to_contain_text("failure detail unknown")
    failed.locator("summary").click()
    expect(failed.locator("details div").nth(1)).to_have_text("src/app.py:12 [secret]")
    if page.context.browser.browser_type.name == "chromium":
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    failed.get_by_role("button", name="Copy fix prompt").click()
    expect(page.locator("#toast")).to_contain_text("Fix prompt copied")
    page.route("**/api/package-sync/fix/beta-tools?package=fleet-ratchets", answer(
        {"repo": "beta-tools", "number": 7, "url": "u", "existed": False, "chief": "sent"}))
    failed.get_by_role("button", name="Send to chief").click()
    expect(failed.get_by_role("button", name="Sent beta-tools#7")).to_be_disabled()
    # Nothing restarts until asked: the offer opens a confirm, and only its action posts.
    restarts = []
    page.route("**/api/package-sync/restart/alpha-site?package=fleet-helpers",
               lambda route: restarts.append(route.request.url) or answer({"restarted": "alpha-site"})(route))
    sheet.get_by_role("button", name="Restart…").click()
    assert restarts == []
    page.get_by_role("button", name="Restart app", exact=True).click()
    expect(sheet.get_by_role("button", name="Restarted")).to_be_disabled()
    assert len(restarts) == 1


def _check_source_groups(card) -> None:
    folds = card.locator("#packageSyncGroups > details")
    expect(folds.locator("summary")).to_have_text(["GitLab 5", "GitHub 1", "Other 1"])
    assert folds.evaluate_all("els => els.map(e => e.open)") == [True, False, False]
    github = card.locator('[data-fold="packages-github"]')
    github.locator("summary").click()
    # One line per app, every package on it: a pill only where it is not up to date.
    line = github.locator("li")
    expect(line).to_have_count(1)
    expect(line.locator(".package-sync-state")).to_contain_text(["fleet-helpersBehind", "fleet-ratchetsUp to date"])
    # Each package says where it comes from, and then what clears its state or that nothing does.
    expect(line.locator(".git-sync-reasons")).to_have_text([
        "source: GitHub release · requirements.txt line 7 pins 1.0.0 · installed 1.0.0",
        "To clear: bump the pin to 1.1.0 (in the repo, then pull it)",
        "source: GitHub release · requirements.txt line 7 pins 1.1.0 · installed unknown: no .venv · nothing to clear"])
    expect(line.locator(".chip")).to_have_text(["Behind"])
    # The name and the packages start at one edge, whatever the name's length.
    lefts = line.evaluate("""li => ['.package-sync-app-name', '.package-sync-state'].map(
        q => Math.round(li.querySelector(q).getBoundingClientRect().left))""")
    assert lefts[0] == lefts[1], lefts
    expect(github.locator("button")).to_have_count(0)
    expect(card.locator('[data-fold="packages-other"] button')).to_have_count(0)
    github.locator("summary").click()


def _publish_run(over: bool = False) -> dict:
    """A publish of two releases, in the first one's upload, or over with that upload failed."""
    def step(key: str, label: str, state: str = "waiting", reason: str = "") -> dict:
        begun = state in ("done", "running", "failed")
        return {"key": key, "label": label, "state": state, "reason": reason,
                "started_at": "2026-01-01T00:00:00Z" if begun else None,
                "finished_at": "2026-01-01T00:00:03Z" if state in ("done", "failed") else None}

    def item(tag: str, name: str, *states: str) -> dict:
        labels = ("Push the tag", "Dry run", "Build and upload", "Read the digests back")
        return {"id": tag, "name": name, "steps": [
            step(label, label, state, "the registry refused the upload" if state == "failed" else "")
            for label, state in zip(labels, states)]}

    first = ("done", "done", "failed", "not-run") if over else ("done", "done", "running", "waiting")
    later = ("not-run",) * 4 if over else ("waiting",) * 4
    return {**_IDLE, "run": 1, "state": "done" if over else "running", "total": 2, "done": 2 if over else 0,
            "current": None if over else "ratchets-v1.1.0", "started_at": "2026-01-01T00:00:00Z",
            "finished_at": "2026-01-01T00:01:12Z" if over else None, "step": "Build and upload",
            "items": [item("ratchets-v1.1.0", "fleet-ratchets 1.1.0", *first),
                      item("helpers-v1.1.0", "fleet-helpers 1.1.0", *later)]}


_LOOKS = """el => { const s = getComputedStyle(el); return [s.fontSize, s.color]; }"""


def _reads_as_the_usage_footnote(page: Page, *lines) -> None:
    """Every secondary line has the Usage card footnote's size and colour."""
    want = page.evaluate("""() => {
        const p = document.body.appendChild(document.createElement('p'));
        p.className = 'usage-card-footer';
        const s = getComputedStyle(p);
        const look = [s.fontSize, s.color];
        p.remove();
        return look;
    }""")
    for line in lines:
        assert stable_eval(line.first, _LOOKS) == want


def _check_about(page: Page, section) -> None:
    section.get_by_role("button", name="About releases on second").click()
    surface(page, "code.package-releases-about")
    about = page.locator("#packageReleasesAbout")
    expect(about).to_contain_text("covering every package released from that source")
    _reads_as_the_usage_footnote(page, about.locator("p"), page.locator("#packageGoLiveHelp"),
                                 section.locator('[data-part="foot"]'))
    about.get_by_role("button", name="Close").click()
    expect(about).to_be_hidden()


def _check_publish_sheet(page: Page, section, now: dict, base: dict):
    """The sheet shows each step; closed, the card counts the run and opens it again."""
    surface(page, "code.package-publish")
    sheet = page.locator("#packagePublishSheet")
    expect(sheet.locator('[data-part="intro"]')).to_contain_text(re.compile(r"Publishing 1 of 2.*You can close this sheet"))
    expect(sheet.locator(".chip")).to_have_text(
        ["publishing…", "done", "done", "running…", "waiting", "waiting", "waiting", "waiting", "waiting", "waiting"])
    expect(sheet.locator("li").nth(1)).to_contain_text("Push the tag3s")
    expect(sheet.locator('[data-part="done"]')).to_be_disabled()
    _reads_as_the_usage_footnote(page, sheet.locator('[data-part="intro"]'), sheet.locator("li .package-publish-time"))
    sheet.locator(".detail-close").click()
    expect(sheet).to_be_hidden()
    expect(section.locator('[data-part="now"]')).to_contain_text("fleet-ratchets 1.1.0 · build and upload")
    section.get_by_role("button", name="View").click()
    expect(sheet).to_be_visible()
    sheet.locator(".detail-close").click()
    section.get_by_role("button", name="Publishing 1 of 2…").click()
    expect(sheet).to_be_visible()
    # A reload opens the running publish again, on its own.
    page.reload(wait_until="domcontentloaded")
    expect(sheet).to_be_visible()
    expect(sheet.locator("li").first).to_contain_text("fleet-ratchets 1.1.0")
    sheet.locator(".detail-close").click()
    return sheet


def _check_publish_report(sheet) -> None:
    expect(sheet.locator('[data-part="intro"]')).to_contain_text("Done: 2 releases run in 1m 12s, 1 skipped.")
    expect(sheet.locator('[data-part="totals"] li')).to_have_text(
        [re.compile("^Published1.*fleet-ratchets"), re.compile("^Skipped1.*fleet-helpers")])
    failed = sheet.locator('li[data-step="failed"]')
    expect(failed.locator(".git-sync-reasons")).to_have_text("the registry refused the upload")
    expect(sheet.locator('li[data-step="not-run"]')).to_have_count(5)
    # A release no step ran for says why itself.
    expect(sheet.locator('li[data-id="helpers-v1.1.0"]')).to_contain_text("never moved")
    sheet.get_by_role("button", name="Close", exact=True).last.click()
    expect(sheet).to_be_hidden()


def _check_releases(page: Page, card, answer) -> None:
    # Each release's state on the second host; Publish asks once, sends, and shows each result.
    def release(package: str, state: str, why: str = "") -> dict:
        return {"package": package, "version": "1.1.0", "tag": f"{package[6:]}-v1.1.0", "state": state, "why": why,
                "channel": "GitLab package registry", "fix": "do this" if state == "unknown" else ""}

    base = {"configured": True, "remote": "second", "error": None, "checked_at": "2026-01-01T00:00:00Z", "source": "origin",
            "checkout": "X:/release-source", "checkout_detected": True, "second_detected": True, "run": _IDLE}
    moved = release("fleet-helpers", "different-commit", "the tag on second points at another commit")
    older = {**release("fleet-ratchets", "missing-tag"), "version": "1.0.0", "tag": "ratchets-v1.0.0", "latest": False}
    now = {"body": {**base, "releases": [release("fleet-ratchets", "missing-tag"), older, moved]}}
    page.route(re.compile(r".*/api/package-sync-releases(\?.*)?$"), lambda route: answer(now["body"])(route))
    busy = _publish_run()
    sent = []

    def start(route):
        sent.append(route.request.post_data_json)
        now["body"] = {**base, "releases": [], "run": busy}
        answer(busy)(route)

    page.route("**/api/package-sync/publish-releases", start)
    page.locator("#gitSyncSheet").get_by_role("button", name="Check releases").click()
    expect(page.locator("#gitSyncSheet")).not_to_be_visible()
    section = card.locator("#packageReleases")
    expect(section.locator("h3")).to_have_text("Releases on second")
    expect(section.locator(".chip")).to_have_text(["missing tag", "missing tag", "different commit"])
    expect(section.get_by_role("button", name="Publish ratchets-v1.0.0")).to_be_visible()
    # The button says what it sends, so no row does; what the setting covers is behind the info button.
    expect(section).not_to_contain_text("Publish sends it")
    _check_about(page, section)
    # Its heading, buttons and rows start where the card's other heading does.
    lefts = card.evaluate("""c => ['#packageSyncSourcesHead', '#packageReleases h3', '#packageReleases .card-toolbar button',
        '#packageReleases .action-row-main > *'].map(q => Math.round(c.querySelector(q).getBoundingClientRect().left))""")
    assert len(set(lefts)) == 1, lefts
    expect(section.locator(".action-row-meta-text").nth(2)).to_have_css("white-space", "normal")
    section.get_by_role("button", name="Publish 1 to second").click()
    expect(page.locator("#confirmDialogMessage")).to_contain_text("Sends ratchets-v1.1.0:")
    assert sent == []
    page.locator("#confirmDialogOk").click()
    sheet = _check_publish_sheet(page, section, now, base)
    now["body"] = {**base, "releases": [release("fleet-ratchets", "in-sync"), older, moved], "run": {
        **_publish_run(over=True), "results": [
            {"tag": "ratchets-v1.1.0", "state": "published", "detail": "2 files"},
            {"tag": "helpers-v1.1.0", "state": "skipped", "detail": "never moved"}]}}
    _fake_clock.jump_interval(page, 2000, "package-sync-releases")
    expect(page.locator("#toast")).to_contain_text("Published 1 of 1 releases to second, skipped 1 at another commit")
    page.locator("#toast .toast-action").click()
    _check_publish_report(sheet)
    expect(section.locator(".action-row-meta").first).to_contain_text(
        "in sync · GitLab package registry · last publish: published (2 files)")
    expect(section.locator(".chip")).to_have_text(["missing tag", "different commit"])
    expect(section).not_to_contain_text("never moved")  # the check's reason is the row's one word on it
    expect(section.get_by_role("button", name="Publish to second")).to_be_disabled()
    section.get_by_role("button", name="Publish ratchets-v1.0.0").click()
    expect(page.locator("#confirmDialogMessage")).to_contain_text("Sends ratchets-v1.0.0:")
    page.locator("#confirmDialogClose").click()
    assert sent == [{"tags": []}]
    # Files listed without digests: Repair on the row and, with nothing to publish, on the main button.
    bare = {**release("fleet-ratchets", "unknown", "the registry omits digests"), "repairable": True}
    listed = [bare, release("fleet-helpers", "unknown", "only a new release can be checked")]
    now["body"] = {**base, "releases": listed}
    section.get_by_role("button", name="Check").click()
    expect(section.get_by_role("button", name=re.compile("^Repair"))).to_have_text(["Repair on second", "Repair"])
    expect(section.locator(".action-row-meta").first).to_contain_text("the registry omits digests · to clear: do this")
    section.get_by_role("button", name="Repair ratchets-v1.1.0").click()
    expect(page.locator("#confirmDialogMessage")).to_contain_text("Deletes fleet-ratchets 1.1.0 from the package registry")
    page.locator("#confirmDialogClose").click()
    section.get_by_role("button", name="Repair on second").click()
    assert len(sent) == 1
    page.locator("#confirmDialogOk").click()
    expect(page.locator("#packagePublishSheet h2")).to_contain_text("second")
    assert sent[1:] == [{"tags": ["ratchets-v1.1.0"], "repair": True}]
    now["body"] = {**base, "releases": listed, "run": {**_publish_run(over=True), "items": [], "results": []}}
    _fake_clock.jump_interval(page, 2000, "package-sync-releases")
    sheet.get_by_role("button", name="Close", exact=True).last.click()
    expect(section.get_by_role("button", name="Repair on second")).to_be_enabled()
    _set_up_releases(page, section, answer, now)


def _set_up_releases(page: Page, section, answer, now) -> None:
    # With no second host the section says so and leads to Settings, where a remote is picked and saved.
    now["body"] = {"configured": False, "remote": "", "why": "the checkout has no remote besides origin",
                   "error": None, "checked_at": None, "releases": [], "run": _IDLE}
    page.evaluate("document.dispatchEvent(new CustomEvent('launcher:release-settings'))")
    expect(section).to_contain_text("Second git host: unknown, the checkout has no remote besides origin.")
    expect(section.get_by_role("button", name="Check")).to_have_count(0)
    page.route("**/api/package-sync-releases/setup", answer({
        "checkout": "X:/release-source", "source": "origin", "second": "copy", "checkout_detected": True,
        "second_detected": True, "why": "", "remotes": ["origin", "copy", "second"],
        "glab": {"state": "unknown", "host": "git.example.com"}}))
    saved = []

    def config(route):
        if route.request.method != "POST":
            return route.fallback()
        saved.append(route.request.post_data_json)
        answer({"ok": True})(route)

    page.route("**/api/config", config)
    page.route("**/api/documents/package-releases", answer({
        "title": "Package sync and releases", "repo": "r", "updated": None, "content": "# The mirror"}))
    section.get_by_role("button", name="Set it up in Settings").click()
    folders = page.locator("#foldersSheet")
    expect(folders.locator("#releaseCheckout")).to_have_value("X:/release-source")
    expect(folders.locator("#releaseGlab")).to_have_text("glab for git.example.com: unknown")
    expect(folders.locator("#releaseSecond")).to_have_value("copy")
    expect(folders).to_contain_text("Detected on this computer: the checkout and the second remote.")
    folders.locator("#releaseSecond").select_option("second")
    expect(page.locator("#toast")).to_contain_text("Release settings saved.")
    assert saved == [{"release_second_remote": "second"}]
    # The explainer opens over the sheet, and Back returns to it.
    folders.get_by_role("button", name="How it works").click()
    reader = page.locator("#documentSheet")
    expect(reader).to_contain_text("The mirror")
    reader.locator("[data-sheet-back]").click()
    folders.locator("[data-sheet-close]").first.click()
    page.evaluate("document.getElementById('paneSettings').close()")  # back to the Code tab


def check_package_sync(page: Page) -> None:
    running = {**_IDLE, "run": 1, "state": "running", "total": 6, "current": _label("alpha-site", "fleet-helpers"), "started_at": "s",
               "step": "running its gate (verify-before-ship)", "step_at": "2026-01-01T00:00:00Z",
               "items": _ITEMS}
    progress = {"now": running}

    def answer(body):
        return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route(re.compile(r".*/api/package-sync(\?.*)?$"), answer({"packages": _PACKAGES, "repos": _ROWS + _STATE_ROWS, "run": _IDLE}))
    posted = []
    page.route("**/api/package-sync/run",
               lambda route: posted.append(route.request.post_data_json) or answer(running)(route))
    page.route("**/api/package-sync-progress", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(progress["now"])))

    card = page.locator("#packageSyncCard")
    # Sync all's sheet is open: its row for the package source leads here.
    _check_releases(page, card, answer)
    expect(card.locator("#packageSyncList .action-row-meta").first).to_have_text("1.0.0 · fleet-helpersbehind: 1.0.0 to 1.1.0")
    expect(card.locator("#packageSyncList > li").first.locator(".git-sync-reasons")).to_have_text([
        "source: GitLab package registry (but the pin line names: GitHub release) · requirements.txt line 7 pins 1.0.0"
        " · installed 1.0.0", "To clear: bump the pin to 1.1.0 (press Update)"])
    # The lines push the row taller; they never squash its name or its chip.
    squashed = card.locator("#packageSyncList > li").first.evaluate("""li => ['.action-row-title', '.action-row-meta'].filter(
        q => { const e = li.querySelector(q); return e.clientHeight < e.scrollHeight - 1; })""")
    assert squashed == []
    expect(card.locator("#packageSyncOut .action-row-meta")).to_contain_text(
        "not live: 1.0.0 is installed, 1.1.0 is pinned, app serves abc1234")
    expect(card.locator("#packageSyncOut")).to_contain_text("installed 1.0.0, pinned 1.1.0")
    expect(card.locator("#packageSyncOut")).not_to_contain_text("up to date")
    expect(card.get_by_role("switch", name="Go live automatically")).to_have_attribute("aria-checked", "true")
    expect(card.locator("#packageSyncInHead")).to_have_text("In this update · 5 package moves")
    expect(card.locator("#packageSyncSources")).to_have_text(
        "fleet-helpers: latest 1.1.0 on GitHubfleet-ratchets: latest 1.1.0 on GitHub")
    expect(card.locator("#packageSyncGo")).to_have_text("Update 5")
    expect(card.locator("#packageSyncBody > .card-toolbar button")).to_have_count(2)
    expect(card.locator("#packageSyncMeta")).to_have_text("5")
    expect(card.get_by_role("button", name="Revert to 0.8.0")).to_be_visible()
    _check_source_groups(card)
    _check_refresh_toast(page, card, answer)
    _check_one_row(page, card)

    card.locator("#packageSyncGo").click()
    sheet = page.locator("#packageSyncSheet")
    expect(page.locator('[data-surface="code.package-sync-run"]')).to_be_visible()
    surface(page, "code.package-sync-run")
    # Source lines read apart from repo rows, in their own section.
    expect(sheet.locator("#packageSyncSheetSources .package-sync-source")).to_have_count(2)
    expect(sheet.locator("li .package-sync-source")).to_have_count(0)
    expect(sheet.locator("#packageSyncSheetIn > li").nth(2)).to_contain_text("beta-tools · fleet-ratchets · 0.9.0 → 1.1.0")
    expect(sheet.locator("#packageSyncSheetOut > li")).to_contain_text("gamma-lab · fleet-ratchets · 1.1.0")
    sheet.locator("#packageSyncConfirm").click()
    expect(sheet.locator("#packageSyncIntro")).to_contain_text("Updating 1 of 5 package moves")
    expect(sheet.locator("#packageSyncSheetIn > li")).to_have_count(5)
    expect(sheet.locator("#packageSyncSheetIn > li").first).to_contain_text("alpha-site · fleet-helpers · 1.0.0 → 1.1.0")
    expect(sheet.locator("#packageSyncConfirm")).to_be_disabled()
    expect(sheet.locator("#packageSyncSheetIn > li").first).to_contain_text(
        re.compile(r"running its gate \(verify-before-ship\), \d"))

    _check_closed_run(page, card, sheet, progress, running)

    # The end: a totals toast, and Report reopens the summary.
    progress["now"] = {**running, "state": "done", "done": 2, "current": None, "results": _RESULTS, "finished_at": "f"}
    _fake_clock.jump_interval(page, 1000, "package-sync-progress")
    expect(page.locator("#toast")).to_contain_text("Update: failed 1 · gate failed 1 · skipped 1 · unknown 1 · up to date 1 · updated 1")
    page.locator("#toast .toast-action").click()
    expect(sheet.locator('#packageSyncSummary li[data-step="failed"]')).to_contain_text("beta-tools (fleet-ratchets 0.9.0 → 1.1.0)")
    _check_report(sheet)
    expect(sheet.locator('#packageSyncSheetIn > li[data-step="failed"]').first).to_contain_text("security ratchet: FAIL")
    _check_offers(page, sheet, answer)

    _check_retry_skipped(page, sheet, progress, running, answer)

    assert posted == [{}]
    # The card's own row carries the failed gate, its checks and the hand-off.
    row = card.locator("li.action-row").filter(has_text="beta-tools")
    expect(row).to_contain_text("gate failed")
    expect(row.locator("summary")).to_have_text("Failing checks")
    expect(row.get_by_role("button", name="Sent beta-tools#7")).to_be_disabled()
