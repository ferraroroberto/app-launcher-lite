"""The Team mirrors card on the Code tab and its Link and Publish sheets.

/api/team-mirror, the row checks and the POSTs are mocked before goto() (#510),
so the rows, the preview and the publish answer are fixed; the server side has
its own tests against real throwaway repos. Every name here is invented.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e.fixtures.waits import stable_eval, wait_until

pytestmark = pytest.mark.smoke

CHECKED = "2026-01-01T10:00:00Z"
LINK = {"team_url": "https://github.com/team-org/beta.git", "branch": "main", "leave_out": ["private"]}


def _row(project, state, link=True, stale=False, source="gitlab", **status):
    return {
        "project": project,
        "link": dict(LINK) if link else None,
        "host": "github" if link else None,
        "source": source,
        "status": {"project": project, "state": state, "checked_at": CHECKED, "stale": stale, **status},
    }


LIST = {
    "identity": {"name": "Work Robot", "email": "robot@team-host.test"},
    "refresh_minutes": 30,
    "default_leave_out": ["LICENSE"],
    # The server's order: linked or not, then GitLab, GitHub and the rest, each A to Z.
    "projects": [
        _row("beta", "behind", behind=3, team_changes=1, published_before=True,
             scan={"state": "clear", "findings": [], "unknown": {}, "scanned": 12}),
        _row("delta", "behind", stale=True, behind=1, team_changes=0),
        _row("gamma", "up_to_date", stale=True, source="github", behind=0),
        _row("alpha", "not_linked", link=False, source="unknown"),
    ],
}
# The list once alpha is linked: no unlinked row is left, and alpha ends the linked ones.
ALL_LINKED = {**LIST, "projects": [*LIST["projects"][:3], _row("alpha", "unchecked", source="unknown")]}

PREVIEW_BETA = {
    "project": "beta", "host": "github", "identity": LIST["identity"], "up_to_date": False,
    "new_commits": 3, "publish_recorded": True,
    "changes": [{"status": "A", "path": "app/util.py"}, {"status": "M", "path": "README.md"},
                {"status": "D", "path": "old.txt"}],
    "scan": {"state": "clear", "findings": [], "unknown": {}, "scanned": 12},
    "team_changes": [{"sha": "abc1234", "subject": "docs: team note"}],
    "needs_confirmation": True, "pr_title": "Mirror update", "pr_body": "- feat: add util",
    "pr_body_source": "subjects", "can_publish": True, "left_out": ["private", "LICENSE"],
}

PREVIEW_DELTA = {
    **PREVIEW_BETA, "project": "delta", "team_changes": [], "needs_confirmation": False, "can_publish": False,
    "scan": {"state": "blocked", "unknown": {}, "scanned": 4, "review": "reviewed-1",
             "findings": [{"path": "docs/guide.md", "line": line, "rule": "term-app", "in_file": True,
                           "before": "see ", "match": "Zorblatt", "after": " here"} for line in (3, 9)]},
}
CHECKED_DELTA = {**LIST["projects"][1]["status"], "stale": False, "behind": 2}


NO_LIST = "This computer has no privacy term list, so nothing is published."
PREVIEW_GAMMA = {
    **PREVIEW_DELTA, "project": "gamma",
    "scan": {"state": "unknown", "findings": [], "unknown": {"term-list": NO_LIST}, "scanned": 12},
}


def _json(route: Route, body, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def _install(page: Page) -> dict:
    sent: dict = {"publish": [], "link": [], "held": [], "lists": 0}

    def listing(route: Route):
        sent["lists"] += 1
        _json(route, ALL_LINKED if sent["link"] else LIST)

    page.route(re.compile(r".*/api/team-mirror(\?.*)?$"), listing)
    page.route("**/api/team-mirror/beta/preview", lambda r: _json(r, PREVIEW_BETA))
    page.route("**/api/team-mirror/delta/preview", lambda r: _json(r, PREVIEW_DELTA))
    page.route("**/api/team-mirror/test-access",
               lambda r: _json(r, {"ok": False, "error": "no repository at that URL, or it is private to this account"}))

    def publish(route: Route):  # answered later, by hand
        sent["publish"].append(json.loads(route.request.post_data or "{}"))
        sent["held"].append(route)

    def link(route: Route):
        sent["link"].append((route.request.method, json.loads(route.request.post_data or "{}")))
        _json(route, {"ok": True})

    def publish_delta(route: Route):
        sent["publish"].append(json.loads(route.request.post_data or "{}"))
        _json(route, {"result": "blocked", "stale_review": True, "scan": PREVIEW_DELTA["scan"]})

    page.route("**/api/team-mirror/delta/publish", publish_delta)
    page.route("**/api/team-mirror/beta/publish", publish)
    page.route("**/api/team-mirror/links/alpha", link)
    return sent


def _open_card(page: Page, base_url: str):
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.locator("#teamMirrorCard").evaluate("el => { el.open = true; }")
    rows = page.locator("#teamMirrorList .team-mirror-item")
    expect(rows).to_have_count(4, timeout=5_000)
    return rows


def _row_loc(page: Page, project: str):
    return page.locator(f'#teamMirrorList .team-mirror-item[data-id="{project}"]')


def _expect_chips(page: Page, project: str, *chips: tuple) -> None:
    """The row's chips, in order, each as (words, tone)."""
    found = _row_loc(page, project).locator(".chip")
    expect(found).to_have_text([words for words, _ in chips])
    for index, (_, tone) in enumerate(chips):
        expect(found.nth(index)).to_have_attribute("data-tone", tone)


def _the_rows_fill_in_one_by_one(page: Page, base_url: str) -> None:
    """Open the card over saved rows with one slow and one failing check, then settle both."""
    # gamma's check is slow and delta's first one fails.
    slow: list = []
    delta_checks: list = []

    def check_delta(route: Route):
        delta_checks.append(route.request.url)
        if len(delta_checks) == 1:
            _json(route, {"detail": "boom"}, status=500)
        else:
            _json(route, CHECKED_DELTA)

    page.route("**/api/team-mirror-status/gamma*", lambda r: slow.append(r))
    page.route("**/api/team-mirror-status/delta*", check_delta)
    _open_card(page, base_url)

    # Every row shows its saved state and age at once, with gamma's check still
    # out; the failed one keeps its words, and the others are untouched.
    linked, unlinked = (page.locator(f'#teamMirrorList [data-fold="{k}"]') for k in ("linked", "unlinked"))
    expect(page.locator("#teamMirrorList summary")).to_have_text(["Linked 3", "Not linked 1"])
    expect(linked.locator("li")).to_have_text(
        ["GitLab", re.compile("^beta"), re.compile("^delta"), "GitHub", re.compile("^gamma")])
    expect(unlinked.locator("li")).to_have_text(["Other", re.compile("^alpha")])
    expect(linked).to_have_attribute("open", "")
    expect(unlinked).not_to_have_attribute("open", "")
    unlinked.locator("summary").press("Enter")
    expect(unlinked).to_have_attribute("open", "")
    expect(_row_loc(page, "alpha")).to_contain_text("Not linked")
    expect(_row_loc(page, "beta")).to_contain_text("Team changed")
    expect(_row_loc(page, "beta")).to_contain_text(re.compile(r"\d+ d ago"))
    expect(_row_loc(page, "gamma")).to_contain_text("Up to date")
    expect(_row_loc(page, "gamma")).to_contain_text("checking")
    expect(_row_loc(page, "delta")).to_contain_text("1 to publish")
    expect(_row_loc(page, "delta")).to_contain_text("check failed")
    # One pill per row, and only a state just read is blue or yellow: gamma's
    # saved one is past its time, and delta's check got no answer. A team change
    # stands in for beta's count.
    _expect_chips(page, "beta", ("Team changed", "attention"))
    _expect_chips(page, "gamma", ("stale", "neutral"))
    _expect_chips(page, "delta", ("check failed", "danger"))
    refresh = _row_loc(page, "gamma").locator(".team-mirror-row-refresh")
    expect(refresh).to_be_disabled()
    # Publish all takes every app behind, a team-changed one too.
    expect(page.locator("#teamMirrorPublishAll")).to_have_text("Publish all (2)")
    expect(page.locator("#teamMirrorFooter")).to_contain_text("checked again after 30 min")
    _json(slow[0], {**LIST["projects"][2]["status"], "stale": False})
    expect(refresh).to_be_enabled()
    expect(_row_loc(page, "gamma")).not_to_contain_text("checking")
    _expect_chips(page, "gamma")
    expect(_row_loc(page, "gamma").locator(".action-row-meta")).to_contain_text("Up to date")
    # A team repo that could not be read leaves neither colour.
    refresh.click()
    wait_until(page, lambda: len(slow) == 2, "gamma's second check")
    _json(slow[1], {**LIST["projects"][2]["status"], "stale": False, "state": "error"})
    expect(_row_loc(page, "gamma")).to_contain_text("Could not check")
    _expect_chips(page, "gamma", ("unknown", "neutral"))

    # A row's own refresh checks that row past the saved one.
    _row_loc(page, "delta").locator(".team-mirror-row-refresh").click()
    _expect_chips(page, "delta", ("2 to publish", "attention"))
    expect(page.locator("#teamMirrorPublishAll")).to_have_text("Publish all (2)")
    assert delta_checks[-1].endswith("/delta?refresh=1")


_IS_MUTED_JS = """el => {
  const probe = el.parentNode.appendChild(document.createElement('p'));
  probe.style.color = 'var(--muted)';
  const same = getComputedStyle(el).color === getComputedStyle(probe).color;
  probe.remove();
  return same;
}"""


def _a_publish_ends_in_close(page: Page, sent: dict) -> None:
    """Publish beta: a failed try, an opened request and a merge."""
    sheet = page.locator("#teamMirrorPreviewSheet")
    why = sheet.locator("#teamMirrorPublishWhy")
    # A team-changed app needs the replace switch; the merge switch turns the
    # button into Open PR only. The button stays off while the publish runs, a
    # failed one can be retried, and a finished one turns it into Close.
    _row_loc(page, "beta").locator(".action-row-main").click()
    expect(sheet.locator("#teamMirrorFiles li")).to_have_count(3)
    expect(sheet.locator("#teamMirrorTeamList")).to_contain_text("docs: team note")
    expect(sheet.locator("#teamMirrorLeftOut")).to_have_text("Left out: private, LICENSE")
    # The scan's verdict is not a loading state (data-state), and a clean one reads muted.
    scan = sheet.locator("#teamMirrorScan")
    expect(scan).to_have_attribute("data-verdict", "clear")
    expect(scan).not_to_have_attribute("data-state", re.compile(""))
    assert stable_eval(scan.locator(".team-mirror-scan-head"), _IS_MUTED_JS)
    publish =sheet.locator("#teamMirrorPublish")
    expect(publish).to_have_text("Publish and merge")
    expect(publish).to_be_disabled()
    expect(why).to_have_text("Publish is off: the team's changes are not confirmed.")
    sheet.locator('[data-track="team-mirror-preview.confirm-team"]').click()
    expect(publish).to_be_enabled()
    expect(why).to_be_hidden()
    sheet.locator('[data-track="team-mirror-preview.merge"]').click()
    expect(publish).to_have_text("Open PR only")
    sheet.locator("#teamMirrorPrBody").fill("Edited text")
    publish.click()
    wait_until(page, lambda: len(sent["held"]) == 1, "the first publish")
    # A switch flipped mid-publish does not turn the button back on.
    sheet.locator('[data-track="team-mirror-preview.merge"]').click()
    expect(publish).to_be_disabled()
    expect(publish).to_have_text("Publishing…")
    expect(why).to_have_text("Publish is off: a publish is running.")
    # Closed, the publish goes on, and the row opens it again rather than a new preview.
    intro = sheet.locator("#teamMirrorPreviewIntro")
    expect(intro).to_contain_text("You can close this sheet; the publish goes on.")
    sheet.locator("#teamMirrorPreviewClose").click()
    _row_loc(page, "beta").locator(".action-row-main").click()
    expect(publish).to_have_text("Publishing…")
    sheet.locator('[data-track="team-mirror-preview.merge"]').click()
    _json(sent["held"][0], {"detail": "the push was refused"}, status=500)
    expect(sheet.locator("#teamMirrorResult")).to_contain_text("the push was refused")
    expect(publish).to_have_text("Open PR only")
    expect(publish).to_be_enabled()
    publish.click()
    wait_until(page, lambda: len(sent["held"]) == 2, "the retried publish")
    lists = sent["lists"]
    _json(sent["held"][1], {"result": "pr_opened", "url": "https://github.com/team-org/beta/pull/7",
                            "note": "the host did not allow merging from here", "branch": "mirror/x"})
    expect(sheet.locator("#teamMirrorResult")).to_contain_text("PR opened, not merged")
    expect(sheet.locator("#teamMirrorResult a.reference-pill")).to_have_attribute(
        "href", "https://github.com/team-org/beta/pull/7")
    assert sent["publish"] == [{"mode": "pr_only", "confirm_team_changes": True, "pr_body": "Edited text"}] * 2
    expect(publish).to_have_text("Close")
    expect(publish).to_be_enabled()
    expect(publish).to_have_class(re.compile(r"button-primary"))
    expect(publish).to_have_attribute("data-track", "team-mirror-preview.done")
    expect(why).to_be_hidden()
    wait_until(page, lambda: sent["lists"] > lists, "the rows read again after the publish")
    publish.click()
    expect(sheet).to_be_hidden()

    # The next opening starts as Publish again, and a merged one also ends in Close.
    _row_loc(page, "beta").locator(".action-row-main").click()
    expect(publish).to_have_text("Publish and merge")
    expect(publish).to_have_attribute("data-track", "team-mirror-preview.publish")
    sheet.locator('[data-track="team-mirror-preview.confirm-team"]').click()
    publish.click()
    wait_until(page, lambda: len(sent["held"]) == 3, "the merging publish")
    # One that ends while its sheet is closed is reported by a toast that opens it.
    sheet.locator("#teamMirrorPreviewClose").click()
    _json(sent["held"][2], {"result": "merged"})
    expect(page.locator("#toast")).to_contain_text("beta: Published and merged.")
    page.locator("#toast .toast-action").click()
    expect(sheet.locator("#teamMirrorResult")).to_have_text("Published and merged.")
    expect(publish).to_have_text("Close")
    publish.click()
    expect(sheet).to_be_hidden()


def _a_lagging_copy_is_pulled(page: Page) -> None:
    """A copy behind its origin says so and offers the pull in place of Publish anyway."""
    origin = {"state": "behind", "behind": 2, "can_pull": True, "reason": ""}
    answers = [{**PREVIEW_DELTA, "origin": origin},
               {**PREVIEW_DELTA, "origin": {**origin, "state": "current", "behind": 0, "can_pull": False}}]
    pulls: list = []

    def pull(route: Route):
        pulls.append(route.request.method)
        if len(pulls) == 1:
            _json(route, {"outcome": "skipped", "reason": "dirty"})
        else:
            _json(route, {"outcome": "pulled", "reason": ""})

    page.route("**/api/team-mirror/delta/preview", lambda r: _json(r, answers[len(pulls) // 2]))
    page.route("**/api/team-mirror/delta/pull", pull)
    sheet = page.locator("#teamMirrorPreviewSheet")
    _row_loc(page, "delta").locator(".action-row-main").click()
    line = sheet.locator("#teamMirrorOriginText")
    expect(line).to_have_text("Your copy of delta is 2 commits behind its origin. Pull it, then preview again.")
    expect(sheet.locator("#teamMirrorScan mark")).to_have_count(2)
    expect(sheet.locator("#teamMirrorScan")).not_to_contain_text("publish anyway", ignore_case=True)
    expect(sheet.locator("#teamMirrorPublish")).to_be_disabled()
    button = sheet.locator("#teamMirrorPull")
    button.click()
    expect(line).to_have_text("Not pulled: dirty.")
    # A pull that goes through previews again, with the override back on offer.
    button.click()
    expect(sheet.locator("#teamMirrorOrigin")).to_be_hidden()
    expect(sheet.locator('[data-track="team-mirror-preview.publish-anyway"]')).to_be_visible()
    assert pulls == ["POST", "POST"]
    sheet.locator("#teamMirrorPreviewClose").click()


_ROW_PADDING_JS = """li => {
  const box = li.getBoundingClientRect();
  const style = getComputedStyle(li);
  const kids = [...li.children].map(k => k.getBoundingClientRect());
  return {
    above: Math.min(...kids.map(k => k.top)) - box.top - parseFloat(style.borderTopWidth),
    below: box.bottom - parseFloat(style.borderBottomWidth) - Math.max(...kids.map(k => k.bottom)),
    height: box.height,
    name_mid: kids[0].top + kids[0].height / 2,
    pill_mid: kids[1].top + kids[1].height / 2,
  };
}"""


def _rows_sit_centred_between_their_hairlines(rows) -> None:
    """The space above a row's first line equals the space below its last, and the pill meets the name."""
    count = rows.count()
    assert count, "no rows to measure"
    for i in range(count):
        m = stable_eval(rows.nth(i), _ROW_PADDING_JS)
        assert m["height"] >= 44, m
        assert m["above"] > 0, f"row {i} starts flush against its hairline: {m}"
        assert abs(m["above"] - m["below"]) <= 1, f"row {i} is not centred between its hairlines: {m}"
        assert abs(m["name_mid"] - m["pill_mid"]) <= 1, f"row {i}: the pill is not aligned with the name: {m}"


def _publish_all_runs_every_app(page: Page) -> None:
    """Publish all: a tap with nothing to run says why; one confirm runs every app in order."""
    current = {"one": _row("one", "up_to_date", behind=0)}
    listing = {"projects": [current["one"]]}
    held: list = []
    sent: list = []

    def status(route: Route):
        name = route.request.url.split("/api/team-mirror-status/")[1].split("?")[0]
        _json(route, {**current[name]["status"], "stale": False})

    def publish(route: Route):
        name = route.request.url.split("/api/team-mirror/")[1].split("/")[0]
        sent.append((name, json.loads(route.request.post_data or "{}")))
        if name == "one" and held:
            _json(route, {"result": "merged"})  # the retry, after the rest
        elif name == "one":
            held.append(route)  # answered later, by hand
        elif name == "two":
            _json(route, {"detail": "the push was refused"}, status=502)
        else:
            _json(route, {"result": "blocked", "scan": PREVIEW_DELTA["scan"]})

    # Registered last, so these answer before the routes above.
    page.route(re.compile(r".*/api/team-mirror(\?.*)?$"), lambda r: _json(r, {**LIST, **listing}))
    page.route("**/api/team-mirror-status/**", status)
    page.route(re.compile(r".*/api/team-mirror/(one|two|three)/publish$"), publish)
    button = page.locator("#teamMirrorPublishAll")
    page.locator("#teamMirrorRefresh").click()
    expect(page.locator("#teamMirrorList .team-mirror-item")).to_have_count(1)
    expect(button).to_be_enabled()
    button.click()
    expect(page.locator("#toast")).to_contain_text("Nothing to publish: 1 up to date")

    current.update({
        "one": _row("one", "behind", behind=2, team_changes=0),
        "two": _row("two", "behind", behind=1, team_changes=1),
        "three": _row("three", "behind", behind=4, team_changes=0),
    })
    listing["projects"] = list(current.values())
    page.locator("#teamMirrorRefresh").click()
    expect(button).to_have_text("Publish all (3)")
    button.click()
    sheet = page.locator("#teamMirrorAllSheet")
    items = sheet.locator("#teamMirrorAllList li")
    expect(items).to_have_text([re.compile("^one.*2 commits to publish$"),
                                re.compile("^two.*1 commit to publish · 1 team change will be replaced$"),
                                re.compile("^three.*4 commits to publish$")])
    expect(sheet.locator("#teamMirrorAllWarn")).to_contain_text("overwrites commits other people made")
    _rows_sit_centred_between_their_hairlines(items)
    go = sheet.locator("#teamMirrorAllGo")
    expect(go).to_have_text("Publish all")
    go.click()
    wait_until(page, lambda: len(held) == 1, "the first app's publish")
    expect(items.nth(0).locator(".chip")).to_have_text("publishing…")
    expect(items.nth(1).locator(".chip")).to_have_text("waiting")
    expect(go).to_be_disabled()
    expect(button).to_have_text("Publishing 1 of 3…")
    _json(held[0], {"detail": "the remote end hung up", "transport": True}, status=502)
    # A transport error is tried once more after the rest, and no other failure is.
    # A failure does not stop the run, and a privacy match is skipped, never published over.
    expect(go).to_have_text("Close")
    expect(items.locator(".chip")).to_have_text(["merged", "failed", "skipped"])
    expect(items.nth(0)).to_contain_text("retried and published · first try: the remote end hung up")
    expect(items.nth(1)).to_contain_text("the push was refused")
    expect(items.nth(0)).not_to_contain_text("commits to publish")
    expect(items.nth(2)).to_contain_text("privacy match, open it to review")
    expect(sheet.locator("#teamMirrorAllSummary li")).to_have_text(
        [re.compile("^Merged.*one$"), re.compile("^Skipped.*three$"), re.compile("^Failed.*two$")])
    _rows_sit_centred_between_their_hairlines(items)
    _rows_sit_centred_between_their_hairlines(sheet.locator("#teamMirrorAllSummary li"))
    assert [name for name, _ in sent] == ["one", "two", "three", "one"]
    assert all(body == {"mode": "merge", "confirm_team_changes": True} for _, body in sent)
    go.click()
    expect(sheet).to_be_hidden()
    expect(button).to_have_text("Publish all (3)")


def test_the_card_lists_states_previews_publishes_and_links(authed_page: Page, base_url: str) -> None:
    """One boot for the card and both sheets: the e2e suite's node budget is fixed."""
    page = authed_page
    sent = _install(page)
    held: list = []
    page.route("**/api/team-mirror/gamma/preview", lambda r: held.append(r))  # answered later, by hand
    page.route("**/api/team-mirror/gamma/preview-step", lambda r: _json(r, {"step": "Privacy scan of 12 files"}))
    _the_rows_fill_in_one_by_one(page, base_url)

    # A blocked preview shows each match in its line, grouped by file, and
    # cannot publish until Publish anyway is on.
    sheet = page.locator("#teamMirrorPreviewSheet")
    _row_loc(page, "delta").locator(".action-row-main").click()
    expect(sheet.locator("#teamMirrorScan li")).to_have_count(1)
    expect(sheet.locator("#teamMirrorScan .team-mirror-file")).to_have_text("docs/guide.md · 2 findings")
    expect(sheet.locator("#teamMirrorScan mark")).to_have_text(["Zorblatt", "Zorblatt"])
    expect(sheet.locator("#teamMirrorScan code").first).to_have_text("see Zorblatt here")
    expect(sheet.locator("#teamMirrorScan")).to_contain_text("2 findings in 1 file will go to the team repo")
    expect(sheet.locator("#teamMirrorPublish")).to_be_disabled()
    why = sheet.locator("#teamMirrorPublishWhy")
    expect(why).to_have_text("Publish is off: the privacy scan found personal data.")
    anyway = sheet.locator('[data-track="team-mirror-preview.publish-anyway"]')
    anyway.click()
    sheet.locator("#teamMirrorPublish").click()
    # Findings the server no longer holds as reviewed come back with the switch off.
    expect(sheet.locator("#teamMirrorResult")).to_contain_text("findings changed")
    expect(anyway).to_have_attribute("aria-checked", "false")
    expect(sheet.locator("#teamMirrorPublish")).to_be_disabled()
    expect(sheet.locator("#teamMirrorPublish")).to_have_text("Publish and merge")
    assert sent["publish"].pop() == {"mode": "merge", "confirm_team_changes": False,
                                     "pr_body": "- feat: add util", "publish_anyway": "reviewed-1"}
    sheet.locator("#teamMirrorPreviewClose").click()
    expect(sheet).to_be_hidden()

    # While a preview runs the sheet names its step; with no term list it then
    # shows one cause-and-fix line and says why Publish is off.
    _row_loc(page, "gamma").locator(".action-row-main").click()
    expect(why).to_have_text("Publish is off: the preview is still running.")
    expect(sheet.locator("#teamMirrorPreviewState")).to_contain_text("Privacy scan of 12 files", timeout=8_000)
    _json(held[0], PREVIEW_GAMMA)
    expect(sheet.locator("#teamMirrorScan .team-mirror-term-list")).to_contain_text(NO_LIST)
    expect(sheet.locator("#teamMirrorScan li, #teamMirrorScan .team-mirror-scan-head")).to_have_count(0)
    expect(sheet.locator("#teamMirrorPublish")).to_be_disabled()
    expect(why).to_have_text("Publish is off: the privacy scan could not run in full.")
    sheet.locator("#teamMirrorPreviewClose").click()

    _a_publish_ends_in_close(page, sent)
    _a_lagging_copy_is_pulled(page)

    # Linking: Test access shows the server's sentence; Save sends the fields.
    link = page.locator("#teamMirrorLinkSheet")
    _row_loc(page, "alpha").locator(".action-row-main").click()
    expect(link).to_be_visible()
    expect(link.locator("#teamMirrorAuthor")).to_contain_text("Work Robot")
    expect(link.locator("#teamMirrorLeaveOutInput")).to_have_value("LICENSE")
    link.locator("#teamMirrorUrlInput").fill("https://github.com/team-org/alpha.git")
    link.locator("#teamMirrorLeaveOutInput").fill("private\nlocal.cfg\n")
    link.locator("#teamMirrorTestAccess").click()
    expect(link.locator("#teamMirrorAccessResult")).to_contain_text("no repository at that URL")
    link.locator('[data-track="team-mirror-link.save"]').click()
    expect(link).to_be_hidden()
    assert sent["link"] == [("PUT", {"team_url": "https://github.com/team-org/alpha.git", "branch": "main",
                                     "leave_out": ["private", "local.cfg"]})]
    # The next read has alpha in the linked section, and an empty section has no heading.
    expect(page.locator("#teamMirrorList .overline")).to_have_text(["GitLab", "GitHub", "Other"])
    expect(page.locator('#teamMirrorList [data-fold="unlinked"]')).to_be_hidden()
    expect(page.locator("#teamMirrorList .team-mirror-item").last).to_have_attribute("data-id", "alpha")

    _publish_all_runs_every_app(page)
