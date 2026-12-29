"""Owner checks on the Board: Your turn's cards, their detail, and the answer sheet."""

from __future__ import annotations

import copy
import re
import time

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.board._chief_support import (
    _QUESTIONS,
    _assert_ref_link_targets,
    _board_payload,
    _capture_chief_input,
    _expect_received,
    _mock_board,
    _mock_board_side_routes,
    _mock_ensure,
    _open_board,
    _plan_with,
    _route_plan_from,
)
from tests.e2e.fixtures.waits import stable_eval, stable_read

pytestmark = pytest.mark.smoke

ARTIFACT = "https://claude.ai/code/artifact/0123abcd"
RUN = ["cd /d C:\\demo && demo.exe pair --device kitchen-speaker --wait-for-the-button --timeout 120 --verbose",
       "<root>\\demo\\demo.exe status"]
FLEET_ROOT = "/srv/fleet"

_OWNER_ITEMS = [
    {"ref": "demo#7", "repo": "demo", "number": 7, "title": "Pair the kitchen speaker",
     "url": "https://gitlab.com/octo/demo/-/issues/7", "state": "OPEN", "kind": "before-start",
     "block": True, "reason": "needs a real device", "try": "hold the pair button for 5 s",
     "run": [{"where": "terminal", "text": RUN[0]}, {"where": "terminal", "text": RUN[1]},
             {"where": "screen", "text": "the speaker's light"}], "expect": "the light turns solid",
     "proof": [], "since": "2026-10-30", "mark": None, "mark_at": None, "mark_until": None},
    {"ref": "demo#9", "repo": "demo", "number": 9, "title": "Read-aloud on the lock screen",
     "url": "https://gitlab.com/octo/demo/-/issues/9", "state": "OPEN", "kind": "validate-after",
     "block": True, "reason": "a live phone", "try": "lock the phone and tap play",
     "proof": ["https://gitlab.com/octo/demo/-/merge_requests/12", ARTIFACT], "since": "2026-10-31",
     "mark": None, "mark_at": None, "mark_until": None},
    {"ref": "demo#11", "repo": "demo", "number": 11, "title": "Swipe to archive",
     "url": "https://gitlab.com/octo/demo/-/issues/11", "state": "OPEN", "kind": "validate-after",
     "block": False, "reason": "", "try": "", "proof": [], "since": "",
     "mark": None, "mark_at": None, "mark_until": None},
]


def _payload() -> dict:
    payload = _board_payload(with_chief=True)
    payload["owner_checks"] = {
        "available": True, "fetched_at": payload["github"]["fetched_at"], "error": None,
        "refreshing": False, "unknown": [{"repo": "other", "reason": "403"}],
        "items": copy.deepcopy(_OWNER_ITEMS),
    }
    payload["fleet_root"] = FLEET_ROOT
    return payload


def _open_owner_board(authed_page: Page, base_url: str) -> tuple[list, list]:
    """Open the Board on the owner-check payload with the answer route stubbed
    to apply every answer; returns the posts it saw and the chief's input."""
    _mock_board(authed_page, _payload())
    _mock_ensure(authed_page, {})
    answers: list = []
    chief_posts = _capture_chief_input(authed_page, answers=answers)
    _open_board(authed_page, base_url)
    return answers, chief_posts


@pytest.mark.iphone
def test_owner_checks_show_in_your_turn_and_answer_through_the_sheet(
    authed_page: Page, base_url: str
) -> None:
    """Each owner check is a Your turn row (title, ref, age), grouped by
    kind and counted in the lane and the header; its tap unfolds why, what to
    try and the links (the artifact opens the artifact). A note with no command
    or expected result says each is not recorded; a label without a readable
    block is listed as "no note", never hidden, and an unreadable repo is said. The sheet answers them: Validated and a typed
    Problem go to the answers route as one batch with the chief's message,
    and the sheet shows a Received row for each at once."""
    answers, chief_posts = _open_owner_board(authed_page, base_url)

    lane = authed_page.locator("#boardColYours")
    expect(lane.locator(".board-count")).to_have_text("3")
    # Owner checks are something that needs you: no "Nothing needs you" above them.
    expect(lane.locator('.board-empty[data-col="your_turn"]')).to_be_hidden()
    expect(authed_page.locator("#boardHeadStatus")).to_contain_text("3")
    groups = lane.locator(".board-owner-group")
    expect(groups).to_have_count(2)
    expect(groups.nth(0).locator(".board-plan-heading")).to_have_text("Before you start (1)")
    expect(groups.nth(1).locator(".board-plan-heading")).to_have_text("Validate to close (2)")
    expect(lane.locator(".board-owner-state")).to_contain_text("1 repo unreadable")
    unknown = lane.locator('.board-owner-row[data-ref="demo#11"]')
    expect(unknown.locator(".board-owner-unknown")).to_have_text("no note")

    row = lane.locator('.board-owner-row[data-ref="demo#9"]')
    expect(row).to_contain_text("demo#9")
    row.locator(".action-row-main").click()
    detail = row.locator(".board-owner-detail")
    expect(detail).to_contain_text("Why: a live phone")
    expect(detail).to_contain_text("Try: lock the phone and tap play")
    expect(detail.locator(".board-owner-missing")).to_have_text(
        ["No command recorded.", "No expected result recorded."])
    expect(detail.locator(".board-owner-run")).to_have_count(0)
    expect(detail.locator('a.board-owner-link[href="' + ARTIFACT + '"]')).to_have_text("Artifact")
    expect(detail.locator("a.board-owner-link")).to_have_text(["Issue #9", "MR !12", "Artifact"])
    box = detail.locator(".board-owner-link").first.bounding_box()
    assert box and box["height"] >= 44, box

    expect(detail.locator('[data-row-action="decision"]')).to_have_text("Answer")
    detail.locator(".board-owner-answer").click()
    dialog = authed_page.locator("#chiefAnswersDialog")
    expect(dialog).to_be_visible()
    # A row's Answer opens its own group's sheet: Validate holds two of the three.
    expect(dialog.locator("#chiefAnswersTitleText")).to_have_text("Owner checks: Validate to close")
    blocks = dialog.locator(".owner-answer")
    expect(blocks).to_have_count(2)
    expect(blocks.nth(1)).to_contain_text("No command recorded: the issue has the label")
    done = dialog.locator("#chiefAnswersDone")
    expect(done).to_be_disabled()
    # Newest first: demo#9 (filed 10-31) leads the undated demo#11.
    blocks.nth(0).locator('.tr-ask-opt[data-answer="validated"]').click()
    blocks.nth(1).locator(".tr-ask-input").fill("the swipe  does nothing")
    expect(done).to_be_enabled()
    done.click()
    _expect_received(dialog, 3)
    assert answers == [[
        {"ref": "demo#9", "kind": "validate-after", "answer": "validated"},
        {"ref": "demo#11", "kind": "validate-after", "answer": "problem", "text": "the swipe does nothing"},
    ]], answers
    # The chief hears which group the answers came from.
    assert chief_posts == [{"data": (
        "Owner checks answered on the Board: Validate to close\n"
        "[demo#9] Validated: Read-aloud on the lock screen\n"
        "[demo#11] Problem found validating Swipe to archive: the swipe does nothing (please file a fix)"
    ), "submit": True}], chief_posts

    # The Before start group's button opens a sheet of that group alone; its
    # answer goes to the route by itself, and the chief hears a Pending as a line.
    answers.clear()
    chief_posts.clear()
    lane.locator(".board-owner-answer-group").first.click()
    expect(dialog.locator("#chiefAnswersTitleText")).to_have_text("Owner checks: Before start")
    expect(dialog.locator(".owner-answer")).to_have_count(1)
    dialog.locator('.tr-ask-opt[data-answer="pending"]').click()
    dialog.locator("#chiefAnswersDone").click()
    # The first sheet's three rows are still on show beside this one's two.
    _expect_received(dialog, 5)
    assert answers == [[{"ref": "demo#7", "kind": "before-start", "answer": "pending"}]], answers
    assert chief_posts == [{"data": (
        "Owner checks answered on the Board: Before start\n"
        "[demo#7] Before-start: pending - Pair the kitchen speaker"
    ), "submit": True}], chief_posts


def _assert_groups_fold_and_keep_their_choice(owner) -> None:
    """Both owner-check groups fold on their own and keep the fold across rebuilds."""
    # Both groups fold on the plan card's summary row, open by default; a
    # folded group keeps its heading and count and hides its rows and answer
    # button, and the choice survives the Board's rebuilds.
    before = owner.locator('.board-owner-group[data-group="before_start"]')
    validate = owner.locator('.board-owner-group[data-group="validate_to_close"]')
    for group in (before, validate):
        expect(group).to_have_attribute("open", "")
        box = stable_read(group.locator("summary").bounding_box)
        assert box and box["height"] >= 44, f"fold row is below a 44px target: {box}"
    expect(before.locator("li.board-owner-row")).to_have_count(1)

    before.locator("summary").click()
    expect(before.locator("li.board-owner-row")).to_be_hidden()
    expect(before.locator(".board-owner-answer-group")).to_be_hidden()
    expect(before.locator("summary")).to_have_text("Before you start (1)")
    # The other group is untouched, and a re-render keeps the fold.
    expect(validate.locator("li.board-owner-row").first).to_be_visible()
    validate.locator('.board-owner-row[data-ref="demo#9"] .action-row-main').click()
    expect(validate.locator(".board-owner-detail")).to_be_visible()
    expect(before.locator("li.board-owner-row")).to_be_hidden()
    before.locator("summary").click()
    expect(before.locator("li.board-owner-row")).to_be_visible()


@pytest.mark.iphone
def test_chief_and_owner_checks_open_separate_sheets(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """The Chief's plan "Answer N questions" opens a sheet of the chief's open
    questions alone; an owner-check row's Answer and the group's "Answer (n)"
    open a sheet of owner checks alone, scrolled to the tapped
    item, with Anything else under it. A Problem there still reaches the chief, in
    the owner-checks message only. The group's state line leads its block, where
    the plan card puts its age line, and each group folds on its own."""
    _mock_board(authed_page, _payload())
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    _mock_ensure(authed_page, {})
    chief_posts = _capture_chief_input(authed_page)
    with authed_page.expect_response(re.compile(r".*/api/status$")):
        _open_board(authed_page, base_url)

    owner = authed_page.locator("#boardColYours .board-owner")
    expect(owner.locator(":scope > *").first).to_have_class(re.compile(r"\bboard-owner-state\b"))

    _assert_groups_fold_and_keep_their_choice(owner)

    dialog = authed_page.locator("#chiefAnswersDialog")
    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    expect(dialog.locator("#chiefAnswersTitleText")).to_have_text("Answer the chief")
    expect(dialog.locator(".chief-answer")).to_have_count(3)
    expect(dialog.locator(".owner-answer")).to_have_count(0)
    expect(dialog.locator("#chiefAnswersAlso")).to_be_visible()
    dialog.locator("#chiefAnswersClose").click()
    expect(dialog).to_be_hidden()

    # Each group's button opens only that group's checks.
    before_btn = owner.locator('.board-owner-group[data-group="before_start"] .board-owner-answer-group')
    validate_btn = owner.locator('.board-owner-group[data-group="validate_to_close"] .board-owner-answer-group')
    expect(before_btn).to_have_text("Answer (1)")
    expect(validate_btn).to_have_text("Answer (2)")
    before_btn.click()
    expect(dialog.locator("#chiefAnswersTitleText")).to_have_text("Owner checks: Before start")
    expect(dialog.locator(".chief-answer")).to_have_count(1)
    expect(dialog.locator('[data-key="owner:demo#7"]')).to_be_visible()
    dialog.locator("#chiefAnswersClose").click()
    expect(dialog).to_be_hidden()
    validate_btn.click()
    expect(dialog.locator("#chiefAnswersTitleText")).to_have_text("Owner checks: Validate to close")
    expect(dialog.locator(".chief-answer")).to_have_count(2)
    expect(dialog.locator(".chief-answer:not(.owner-answer)")).to_have_count(0)
    expect(dialog.locator("#chiefAnswersAlso")).to_be_visible()
    _assert_ref_link_targets(authed_page, dialog)
    dialog.locator("#chiefAnswersClose").click()
    expect(dialog).to_be_hidden()

    row = owner.locator('.board-owner-row[data-ref="demo#11"]')
    row.locator(".action-row-main").click()
    row.locator(".board-owner-answer").click()
    expect(dialog.locator("#chiefAnswersTitleText")).to_have_text("Owner checks: Validate to close")
    expect(dialog.locator('[data-key="owner:demo#11"]')).to_be_in_viewport()
    dialog.locator('[data-key="owner:demo#11"] .tr-ask-input').fill("the swipe does nothing")
    dialog.locator("#chiefAnswersDone").click()
    _expect_received(dialog, 2)
    assert chief_posts == [{"data": (
        "Owner checks answered on the Board: Validate to close\n"
        "[demo#11] Problem found validating Swipe to archive: the swipe does nothing (please file a fix)"
    ), "submit": True}], chief_posts


def test_an_old_check_quotes_the_issue_or_says_it_has_no_try(
    authed_page: Page, base_url: str
) -> None:
    """A check whose recorded Try was the back-fill boilerplate shows the lines
    the issue's own checklist offers, labelled as quoted, or a muted "No specific
    Try on record" when it offers none; a written Try is shown as it always was."""
    payload = _payload()
    old = {"block": True, "reason": "Shipped with no owner check on record", "try": "",
           "try_generic": True, "try_lines": [], "try_from": ""}
    payload["owner_checks"]["items"] = [
        dict(_OWNER_ITEMS[1], **{**old, "try_from": "Acceptance criteria",
                                 "try_lines": ["Open the tab", "The badge counts one"]}),
        dict(_OWNER_ITEMS[2], **old),
    ]
    _mock_board(authed_page, payload)
    _mock_ensure(authed_page, {})
    _open_board(authed_page, base_url)

    lane = authed_page.locator("#boardColYours")
    quoted = lane.locator('.board-owner-row[data-ref="demo#9"]')
    quoted.locator(".action-row-main").click()
    detail = quoted.locator(".board-owner-detail")
    expect(detail).to_contain_text("Try (from the issue's acceptance criteria):")
    expect(detail.locator(".board-owner-try-list li")).to_have_text(["Open the tab", "The badge counts one"])
    expect(detail).not_to_contain_text("Use what this issue shipped")

    bare = lane.locator('.board-owner-row[data-ref="demo#11"]')
    bare.locator(".action-row-main").click()
    expect(bare.locator(".board-owner-try-none")).to_have_text(
        "No specific Try on record. Open the issue to see what it shipped."
    )


def _many_owner_items(n: int) -> list:
    """`n` synthetic owner checks, every third one before-start."""
    items = []
    for i in range(n):
        kind = "before-start" if i % 3 == 0 else "validate-after"
        items.append({
            "ref": f"demo#{100 + i}", "repo": "demo", "number": 100 + i, "title": f"Synthetic check {i}",
            "url": f"https://gitlab.com/octo/demo/-/issues/{100 + i}", "state": "OPEN", "kind": kind,
            "block": True, "reason": "a live phone", "try": "tap it", "proof": [], "since": "2026-10-30",
            "mark": None, "mark_at": None, "mark_until": None,
        })
    return items


@pytest.mark.iphone
def test_a_long_owner_check_group_lists_every_row_with_no_more_row(
    authed_page: Page, base_url: str
) -> None:
    """Twelve checks in one group all render (no "Show N more" fold), the
    heading keeps its count, and the last row scrolls fully above the tab bar."""
    items = _many_owner_items(12)
    for it in items:
        it["kind"] = "validate-after"
    payload = _board_payload(with_chief=True)
    payload["owner_checks"] = {
        "available": True, "fetched_at": payload["github"]["fetched_at"], "error": None,
        "refreshing": False, "unknown": [], "items": items,
    }
    _mock_board(authed_page, payload)
    _mock_ensure(authed_page, {})
    _open_board(authed_page, base_url)

    group = authed_page.locator('#boardColYours .board-owner-group[data-group="validate_to_close"]')
    expect(group.locator("li.board-owner-row")).to_have_count(12)
    expect(group.locator("li")).to_have_count(12)
    expect(group.locator("summary")).to_have_text("Validate to close (12)")
    expect(authed_page.locator(".board-owner-more")).to_have_count(0)

    last = group.locator("li.board-owner-row").nth(11)
    last.scroll_into_view_if_needed()
    expect(last).to_be_in_viewport()
    # On a phone the tab bar is a bottom pill: the last row clears it. The desktop rail is a side column.
    nbox = authed_page.locator("nav.tabs").bounding_box()
    if nbox and nbox["width"] > nbox["height"]:
        box = last.bounding_box()
        assert box and box["y"] + box["height"] <= nbox["y"] + 1, (box, nbox)


def _assert_a_failed_answer_turns_red_and_retries(page: Page, dialog, payload: dict, keys: dict) -> None:
    """The next poll lands the sent answers: every row done but the one GitLab
    refused, red with its reason and a Retry that resends it alone."""
    retried: list = []

    def _retry(route):
        retried.append(route.request.url)
        now = time.time()
        route.fulfill(json={"job": {"key": keys["demo#139"], "kind": "owner_check", "label": "demo#139",
                                    "state": "received", "reason": "", "detail": "", "attempts": 1,
                                    "created_at": now, "updated_at": now}})

    page.route(re.compile(r".*/api/board/answers/[^/]+/retry$"), _retry)
    now = time.time()
    payload["answer_jobs"] = [
        {"key": key, "kind": "owner_check", "label": ref, "attempts": 1, "created_at": now, "updated_at": now,
         **({"state": "failed", "reason": "demo#139: the clear did not land", "detail": ""}
            if ref == "demo#139" else {"state": "done", "reason": "", "detail": "saved"})}
        for ref, key in keys.items()
    ]
    # The open sheet is modal, so the poll is run as the Board's own button runs it.
    page.locator("#boardRefresh").dispatch_event("click")
    failed = dialog.locator('.answer-job[data-delivery="failed"]')
    expect(failed).to_have_count(1)
    expect(failed).to_contain_text("demo#139")
    expect(failed).to_contain_text("did not land")
    expect(dialog.locator('.answer-job[data-delivery="done"]')).to_have_count(39)
    # Landed or failed, nothing is in flight: the group's button is back.
    button = page.locator("#boardColYours .board-owner-answer-group")
    expect(button).to_have_text("Answer (40)")
    expect(button).not_to_have_attribute("aria-busy", "true")
    failed.locator(".answer-job-retry").click()
    expect(dialog.locator('.answer-job[data-delivery="failed"]')).to_have_count(0)
    # The resent one is in flight again, so the sheet would ask one fewer.
    expect(button).to_have_text("Answer (39)")
    assert len(retried) == 1 and keys["demo#139"] in retried[0], retried


def _poll_every_answer_as(payload: dict, keys: dict, state: str) -> None:
    """Have the next Board poll report each sent answer in `state`, newer than the page's own copy."""
    later = time.time() + 1
    payload["answer_jobs"] = [
        {"key": key, "kind": "owner_check", "label": ref, "state": state, "reason": "", "detail": "",
         "attempts": 1, "created_at": later, "updated_at": later}
        for ref, key in keys.items()
    ]


def _assert_a_group_with_nothing_left_to_ask_takes_no_tap(page: Page, payload: dict, keys: dict) -> None:
    """The group's button and a row's Answer while every check's answer is with
    the webapp: busy while it is being sent, off once it is only unconfirmed, and
    a tap opens no sheet either way. Dismissing a not-confirmed row gives its
    check back to the sheet."""
    group = page.locator('#boardColYours .board-owner-group[data-group="validate_to_close"]')
    button = group.locator(".board-owner-answer-group")
    dialog = page.locator("#chiefAnswersDialog")
    expect(button).to_have_text("Sending (40)")
    expect(button).to_have_attribute("aria-busy", "true")
    dialog.locator("#chiefAnswersClose").click()
    row = group.locator('.board-owner-row[data-ref="demo#139"]')
    row.locator(".action-row-main").click()
    expect(row.locator(".board-owner-answer")).to_have_text("Sending")
    for held in (button, row.locator(".board-owner-answer")):
        held.dispatch_event("click")
        expect(dialog).to_be_hidden()

    _poll_every_answer_as(payload, keys, "unconfirmed")
    page.locator("#boardRefresh").click()
    expect(button).to_have_text("Not confirmed (40)")
    expect(button).to_be_disabled()

    dismissed: list = []
    page.route(re.compile(r".*/api/board/answers/[^/]+/dismiss$"),
               lambda route: (dismissed.append(route.request.url), route.fulfill(json={"dismissed": True}))[-1])
    sent = page.locator('#boardChiefPlan .answer-job[data-delivery="unconfirmed"]')
    expect(sent).to_have_count(40)
    sent.filter(has_text="demo#139").locator(".answer-job-dismiss").click()
    expect(sent).to_have_count(39)
    assert len(dismissed) == 1 and keys["demo#139"] in dismissed[0], dismissed
    expect(button).to_have_text("Answer (1)")


def test_done_applies_a_large_sheet_of_tapped_and_typed_answers(
    authed_page: Page, base_url: str
) -> None:
    """Forty owner checks answered with taps and typed text all land: Done
    posts them in requests the server's own per-request cap accepts. Typed
    text that only says it works validates the item and keeps the text as a
    note; any other typed text is a problem report, and the field says which
    before Done. The sheet shows a row per answer at once; one the webapp
    could not apply turns red on the next poll with its reason, the chief
    hears only what landed, and Retry resends that one answer alone. The
    group's button counts only what its sheet would ask, and takes no tap
    while that is nothing."""
    from app.webapp.routers.board.board_owner import _MAX_ANSWERS

    # One group per sheet: the whole batch is Validate's.
    items = [dict(it, kind="validate-after") for it in _many_owner_items(40)]
    payload = _board_payload(with_chief=True)
    payload["owner_checks"] = {
        "available": True, "fetched_at": payload["github"]["fetched_at"], "error": None,
        "refreshing": False, "unknown": [], "items": items,
    }
    # Served from `payload` on every poll, so the test can land the answers.
    authed_page.route(re.compile(r".*/api/board(?:\?.*)?$"), lambda route: route.fulfill(json=payload))
    _mock_board_side_routes(authed_page)
    _mock_ensure(authed_page, {})
    posts: list = []
    keys: dict = {}
    chief_posts = _capture_chief_input(authed_page, answers=posts, failing=("demo#139",), keys=keys)
    _open_board(authed_page, base_url)
    authed_page.locator("#boardColYours .board-owner-answer-group").click()
    dialog = authed_page.locator("#chiefAnswersDialog")
    blocks = dialog.locator(".owner-answer")
    expect(blocks).to_have_count(40)

    typed = {"demo#101": "validated", "demo#102": "Works fine now.", "demo#104": "ok",
             "demo#105": "the button does nothing", "demo#107": "not working"}
    expected = {}
    # Same `since` everywhere, so the sheet lists the higher issue number first.
    for i, it in enumerate(reversed(items)):
        block = blocks.nth(i)
        ref = it["ref"]
        if ref in typed:
            block.locator(".tr-ask-input").fill(typed[ref])
            continue
        block.locator('.tr-ask-opt[data-answer="validated"]').click()
        expected[ref] = {"ref": ref, "kind": it["kind"], "answer": "validated"}
    expected["demo#101"] = {"ref": "demo#101", "kind": "validate-after", "answer": "validated", "text": "validated"}
    expected["demo#102"] = {"ref": "demo#102", "kind": "validate-after", "answer": "validated",
                            "text": "Works fine now."}
    expected["demo#104"] = {"ref": "demo#104", "kind": "validate-after", "answer": "validated", "text": "ok"}
    expected["demo#105"] = {"ref": "demo#105", "kind": "validate-after", "answer": "problem",
                            "text": "the button does nothing"}
    expected["demo#107"] = {"ref": "demo#107", "kind": "validate-after", "answer": "problem", "text": "not working"}
    # The field says what its text will send, before Done.
    expect(dialog.locator('[data-key="owner:demo#101"] .owner-answer-meaning')).to_contain_text("Validated")
    expect(dialog.locator('[data-key="owner:demo#105"] .owner-answer-meaning')).to_contain_text("problem")

    done = dialog.locator("#chiefAnswersDone")
    expect(done).to_be_enabled()
    done.click()
    rows = dialog.locator(".answer-job")
    # Forty answers and the chief's message, each Received before any lands.
    expect(rows).to_have_count(41)
    expect(dialog.locator('.answer-job[data-delivery="received"]')).to_have_count(41)
    assert len(posts) > 1 and all(len(p) <= _MAX_ANSWERS for p in posts), [len(p) for p in posts]
    sent = {a["ref"]: a for p in posts for a in p}
    assert sent == expected, sent
    assert len(chief_posts) == 1, chief_posts
    message = chief_posts[0]["data"]
    assert "[demo#102] Validated: Synthetic check 2 (note: Works fine now.)" in message, message
    assert "[demo#105] Problem found validating Synthetic check 5: the button does nothing" in message, message
    assert "demo#139" not in message, message

    _assert_a_failed_answer_turns_red_and_retries(authed_page, dialog, payload, keys)
    # A second device's view of the same checks: every answer on its way.
    _poll_every_answer_as(payload, keys, "running")
    authed_page.locator("#boardRefresh").dispatch_event("click")
    _assert_a_group_with_nothing_left_to_ask_takes_no_tap(authed_page, payload, keys)


_CLIPBOARD_STUB = (
    "() => { window.__copied = []; Object.defineProperty(navigator, 'clipboard', { configurable: true,"
    " value: { writeText: (t) => { window.__copied.push(t); return Promise.resolve(); } } }); }")


def _assert_run_block_copies_and_scrolls_inside(page: Page, owner, dialog) -> None:
    """The unfolded detail and the answer sheet draw the run lines as code
    blocks, one per place in order, with the expected result under them. Copy
    takes a block's lines with the fleet root for ``<root>``, which the block
    keeps showing; a long line scrolls inside its block and
    neither the page nor the sheet scrolls sideways, in either theme."""
    page.evaluate(_CLIPBOARD_STUB)
    row = owner.locator('.board-owner-row[data-ref="demo#7"]')
    row.locator(".action-row-main").click()
    detail = row.locator(".board-owner-detail")
    blocks = detail.locator(".board-owner-run")
    expect(blocks.locator(".md-block-lang")).to_have_text(["Plain terminal", "On screen"])
    expect(blocks.nth(0).locator("code")).to_have_text("\n".join(RUN), use_inner_text=True)
    expect(detail).to_contain_text("Expect: the light turns solid")
    blocks.nth(0).locator(".md-block-copy").click()
    expect(page.locator("#toast")).to_contain_text("Command copied")
    theme_was = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
    for theme in ("light", "dark"):
        page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
        _assert_scrolls_inside(page, blocks.nth(0))
    page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme_was)

    detail.locator(".board-owner-answer").click()
    sheet_block = dialog.locator('[data-key="owner:demo#7"] .board-owner-run').nth(0)
    _assert_scrolls_inside(page, sheet_block)
    assert stable_eval(dialog, "el => el.scrollWidth - el.clientWidth") <= 0
    sheet_block.locator(".md-block-copy").click()
    # The sheet's own toast: the page's sits under the dialog.
    expect(dialog.locator("#chiefAnswersToast")).to_contain_text("Command copied")
    assert page.evaluate("() => window.__copied") == ["\n".join(RUN).replace("<root>", FLEET_ROOT)] * 2
    dialog.locator("#chiefAnswersClose").click()
    expect(dialog).to_be_hidden()
    row.locator(".action-row-main").click()


def _assert_scrolls_inside(page: Page, block) -> None:
    hidden = stable_eval(block.locator("pre"), "el => el.scrollWidth - el.clientWidth")
    assert hidden > 0, "the long line should overflow its own listing"
    right = stable_eval(block, "el => el.getBoundingClientRect().right")
    assert right <= page.viewport_size["width"], right
    wide = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"the page scrolls sideways by {wide}px"


@pytest.mark.iphone
def test_owner_checks_use_the_chief_answer_form_at_phone_width(
    authed_page: Page, base_url: str
) -> None:
    """A before-start step and a step to validate are answered on the form a
    chief question has: the option rows of their kind, an Other field with its
    paperclip, and Anything else under them. Each choice sends its own
    answer, a note rides with it, and a Problem found waits for its description."""
    authed_page.set_viewport_size({"width": 390, "height": 844})
    _mock_board(authed_page, _payload())
    _mock_ensure(authed_page, {})
    answers: list = []
    chief_posts = _capture_chief_input(authed_page, answers=answers)
    _open_board(authed_page, base_url)

    owner = authed_page.locator("#boardColYours .board-owner")
    dialog = authed_page.locator("#chiefAnswersDialog")
    done = dialog.locator("#chiefAnswersDone")

    _assert_run_block_copies_and_scrolls_inside(authed_page, owner, dialog)

    owner.locator('.board-owner-group[data-group="before_start"] .board-owner-answer-group').click()
    step = dialog.locator('[data-key="owner:demo#7"]')
    labels = step.locator(".tr-ask-opt .tr-ask-label")
    expect(labels).to_have_text(["Done", "Pending", "Pause", "Close (won't do)"])
    expect(step.locator(".tr-ask-other .tr-ask-input")).to_have_count(1)
    expect(step.locator(".tr-ask-other .tr-ask-attach")).to_have_count(1)
    expect(dialog.locator("#chiefAnswersAlso")).to_be_visible()
    overflow = stable_eval(dialog, "el => el.scrollWidth - el.clientWidth")
    assert overflow <= 0, f"the sheet scrolls sideways by {overflow}px"

    step.locator('.tr-ask-opt[data-answer="pause"]').click()
    step.locator(".tr-ask-input").fill("after the move")
    expect(step.locator(".owner-answer-meaning")).to_have_text("Sends Pause, with this as a note.")
    dialog.locator("#chiefAnswersAlso .composer-input").fill("thanks")
    done.click()
    _expect_received(dialog, 2)
    assert answers == [[{"ref": "demo#7", "kind": "before-start", "answer": "pause", "text": "after the move"}]]
    assert chief_posts == [{"data": (
        "Owner checks answered on the Board: Before start\n"
        "[demo#7] Before-start: pause - Pair the kitchen speaker (note: after the move)\n"
        "Also: thanks"
    ), "submit": True}], chief_posts

    answers.clear()
    chief_posts.clear()
    owner.locator('.board-owner-group[data-group="validate_to_close"] .board-owner-answer-group').click()
    check = dialog.locator('[data-key="owner:demo#9"]')
    expect(check.locator(".tr-ask-opt .tr-ask-label")).to_have_text(["Validated", "Problem found"])
    # Problem found alone is no answer yet: it needs its description.
    check.locator('.tr-ask-opt[data-answer="problem"]').click()
    expect(check.locator(".owner-answer-meaning")).to_have_text("Problem found needs a description in Other.")
    expect(done).to_be_disabled()
    check.locator(".tr-ask-input").fill("it stops after a minute")
    expect(done).to_be_enabled()
    done.click()
    _expect_received(dialog, 4)
    assert answers == [[{"ref": "demo#9", "kind": "validate-after", "answer": "problem",
                         "text": "it stops after a minute"}]]
    assert chief_posts == [{"data": (
        "Owner checks answered on the Board: Validate to close\n"
        "[demo#9] Problem found validating Read-aloud on the lock screen: it stops after a minute"
        " (please file a fix)"
    ), "submit": True}], chief_posts

    # No confirmed root: the lines are copied as written, and the toast says so.
    _mock_board(authed_page, {**_payload(), "fleet_root": None})
    _open_board(authed_page, base_url)
    authed_page.evaluate(_CLIPBOARD_STUB)
    row = owner.locator('.board-owner-row[data-ref="demo#7"]')
    row.locator(".action-row-main").click()
    row.locator(".board-owner-detail .md-block-copy").first.click()
    expect(authed_page.locator("#toast")).to_have_text("Command copied with <root> unfilled: fleet folder unknown")
    assert authed_page.evaluate("() => window.__copied") == ["\n".join(RUN)]


@pytest.mark.iphone
def test_an_item_answer_button_shares_the_group_buttons_edges(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """Every full-width button in the Your turn card spans the card's one content
    inset, so an expanded item's Answer and the plan's Answer line up with the
    owner-check group's."""
    authed_page.set_viewport_size({"width": 390, "height": 844})
    _open_owner_board(authed_page, base_url)
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    authed_page.reload()
    group = authed_page.locator('#boardColYours .board-owner-group[data-group="before_start"]')
    group.locator(".board-owner-row .action-row-main").first.click()
    item_btn = group.locator(".board-owner-answer")
    group_btn = group.locator(".board-owner-answer-group")
    expect(item_btn).to_be_visible()
    edges = "el => { const r = el.getBoundingClientRect(); return [r.left, r.right]; }"
    assert stable_eval(item_btn, edges) == stable_eval(group_btn, edges)
    plan_btn = authed_page.locator("#boardChiefPlan .board-plan-answer")
    expect(plan_btn).to_be_visible()
    assert stable_eval(plan_btn, edges) == stable_eval(group_btn, edges)
