"""The chief's answer sheet: questions, Done and attachments."""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._contrast import contrast_ratio
from tests.e2e._surface import surface
from tests.e2e.board import _journal_support as journal
from tests.e2e.board._chief_support import (
    _CHIEF_UPLOAD,
    _QUESTIONS,
    _assert_ref_link_targets,
    _board_payload,
    _capture_chief_input,
    _expect_received,
    _mock_board,
    _mock_chief_upload,
    _mock_ensure,
    _open_board,
    _paste_image,
    _plan_with,
    _PNG_1x1,
    _route_plan_from,
)
from tests.e2e.fixtures.ui import HeldUploads
from tests.e2e.fixtures.waits import stable_eval

pytestmark = pytest.mark.smoke

# The shared questions with web addresses in them: a long unbroken one in a
# detail, beside markup and a non-http scheme, and one in a question line.
_PROPOSAL = "https://proposal.e2e.invalid/scored/" + "a" * 90
_DETAIL = f"Scores: {_PROPOSAL}. <b>not bold</b> javascript:alert(1)"
_LINKED_QUESTIONS = [
    _QUESTIONS[0],
    {**_QUESTIONS[1], "detail": _DETAIL},
    {**_QUESTIONS[2], "text": "Remember the last tab? http://tabs.e2e.invalid"},
]


def _assert_answer_sheet_questions(dialog, blocks):
    """Assert the sheet shows each question as specified; return first, second, the first's options and Anything else."""
    first = blocks.nth(0)
    expect(first.locator(".chief-answer-repo")).to_have_text("fleet-config")
    expect(first.locator("a.chief-answer-ref")).to_have_attribute(
        "href", "https://gitlab.com/octo/fleet-config/-/issues/959")
    expect(first.locator(".tr-ask-question")).to_have_text("Approve the four plans?")
    expect(first.locator(".chief-answer-detail")).to_have_text("Each plan ships as its own PR.")
    # The recommended option says so itself: no separate block, no star.
    expect(first.locator(".chief-answer-rec")).to_have_count(0)
    expect(dialog.locator('use[href="#i-star"]')).to_have_count(0)
    options = first.locator(".tr-ask-opt")
    expect(options).to_have_count(3)
    expect(options.nth(0)).to_contain_text("Yes, all four (Recommended)")
    expect(options.nth(0)).to_contain_text("Ship them in order")
    # The recommended option starts picked (#2382), and only it.
    expect(first.locator('.tr-ask-opt[aria-pressed="true"]')).to_have_count(1)
    expect(options.nth(0)).to_have_attribute("aria-pressed", "true")

    second = blocks.nth(1)
    expect(second.locator(".chief-answer-ref")).to_have_count(0)
    expect(second.get_by_text("Pick any number")).to_be_visible()
    # No option carries the recommendation, so nothing is picked for it.
    expect(second.locator('.tr-ask-opt[aria-pressed="true"]')).to_have_count(0)
    # A recommendation no option carries stays, as one quiet line of text.
    rec = second.locator(".chief-answer-rec")
    expect(rec).to_have_text("Recommended: Mon and Wed suit the gym.")
    expect(rec).to_have_class(re.compile(r"\btr-ask-hint\b"))
    expect(rec.locator("svg")).to_have_count(0)

    third = blocks.nth(2)
    expect(third.locator(".tr-ask-question")).to_have_text(_LINKED_QUESTIONS[2]["text"])
    expect(third.locator(".tr-ask-opt")).to_have_count(0)
    expect(third.locator("a.chief-answer-ref")).to_have_attribute(
        "href", "https://gitlab.com/octo/app-launcher/-/issues/1131")

    expect(dialog.locator(".tr-ask-input")).to_have_count(3)  # Other on every item
    # Text, mic, paperclip on every field, as Anything else has. Dictation is off here,
    # so each mic is greyed with the one reason, never left out.
    for i in range(3):
        kinds = blocks.nth(i).locator(".tr-ask-other > *").evaluate_all(
            "els => els.slice(0, 3).map(e => ['tr-ask-input', 'tr-ask-mic', 'tr-ask-attach'].find(c => e.classList.contains(c)))")
        assert kinds == ["tr-ask-input", "tr-ask-mic", "tr-ask-attach"], kinds
    mics = dialog.locator(".tr-ask-mic, .composer-mic")
    expect(mics).to_have_count(4)
    reasons = set(mics.evaluate_all("els => els.map(e => e.getAttribute('aria-disabled') + ' ' + e.title)"))
    assert len(reasons) == 1 and reasons.pop().startswith("true "), "every mic says why it is off"
    expect(third.locator(".tr-ask-input")).to_have_attribute("placeholder", "Your answer")
    # Anything else is the shared composer Chat and Terminal mount: its mic
    # and image controls, but not its Send (Done is the one send) or keys.
    also = dialog.locator("#chiefAnswersAlso")
    expect(also).to_have_class(re.compile(r"\bcomposer\b"))
    expect(also.locator(".composer-input")).to_be_visible()
    expect(also.locator(".composer-mic")).to_be_visible()
    expect(also.locator(".composer-image")).to_be_visible()
    expect(also.locator(".composer-send")).to_be_hidden()
    expect(also.locator(".composer-keys")).to_be_hidden()
    return first, second, options, also


def _assert_description_contrast(option, pressed: str):
    """Assert a row's description holds text contrast in both themes, in the
    given pressed state."""
    expect(option).to_have_attribute("aria-pressed", pressed)
    root = option.page.locator("html")
    theme = root.get_attribute("data-theme")
    ratios = {}
    for shown in ("light", "dark"):
        root.evaluate("(el, t) => el.setAttribute('data-theme', t)", shown)
        ratios[shown] = round(contrast_ratio(option.locator(".tr-ask-desc")), 2)
    root.evaluate("(el, t) => el.setAttribute('data-theme', t)", theme)
    assert min(ratios.values()) >= 4.5, f"description under 4.5:1 (pressed={pressed}): {ratios}"


def _assert_picks_toggle(dialog, options):
    """Assert the sheet's button clears the pre-pick and puts it back, and that
    it fits the sheet in both themes."""
    toggle = dialog.locator("#chiefAnswersPicks")
    picked = dialog.locator('.tr-ask-opt[aria-pressed="true"]')
    expect(toggle).to_have_text("Clear all")
    toggle.click()
    expect(picked).to_have_count(0)
    expect(toggle).to_have_text("Pick all recommended")
    expect(dialog.locator("#chiefAnswersDone")).to_be_disabled()
    root = dialog.page.locator("html")
    theme = root.get_attribute("data-theme")
    for shown in ("light", "dark"):
        root.evaluate("(el, t) => el.setAttribute('data-theme', t)", shown)
        box, sheet = toggle.bounding_box(), dialog.bounding_box()
        assert box and sheet, "toggle or sheet not laid out"
        assert box["x"] >= sheet["x"] and box["x"] + box["width"] <= sheet["x"] + sheet["width"], (shown, box, sheet)
    root.evaluate("(el, t) => el.setAttribute('data-theme', t)", theme)
    toggle.click()
    expect(picked).to_have_count(1)
    expect(options.nth(0)).to_have_attribute("aria-pressed", "true")
    expect(toggle).to_have_text("Clear all")


def _assert_prepick_is_an_answer(dialog, options):
    """Assert the pre-picked recommendation readies Done and the sheet says so,
    then that tapping it off leaves Done waiting with its reason; return Done."""
    done = dialog.locator("#chiefAnswersDone")
    expect(done).to_be_enabled()
    expect(dialog.locator("#chiefAnswersNote")).to_be_hidden()
    expect(dialog.locator("#chiefAnswersDefaults")).to_be_visible()
    options.nth(0).click()
    _assert_description_contrast(options.nth(0), "false")  # recommended, unpicked
    expect(done).to_be_disabled()
    expect(dialog.locator("#chiefAnswersNote")).to_contain_text("Pick or type an answer first")
    return done


def _assert_sheet_fits_viewport(page: Page, dialog) -> None:
    """Assert the sheet is full-screen at phone width and a centred dialog on desktop."""
    viewport = page.viewport_size
    box = dialog.bounding_box()
    assert box, "answer sheet not laid out"
    if viewport["width"] <= 520:
        assert abs(box["width"] - viewport["width"]) < 2 and box["height"] >= viewport["height"] - 2, (
            f"phone sheet should be full-screen: {box} vs {viewport}")
    else:
        assert box["width"] <= 440, f"desktop sheet should stay a centred dialog: {box}"


# Header and defaults geometry against the scrolling dialog: the title row's
# distance below the dialog's top edge, and whether the defaults line and
# Clear all have scrolled out above it.
_PINNED_GEOMETRY = """dialog => {
  const top = dialog.getBoundingClientRect().top;
  const rect = (sel) => dialog.querySelector(sel).getBoundingClientRect();
  const header = rect(".detail-header");
  return {
    scrollTop: dialog.scrollTop,
    headerTop: header.top - top,
    closeInHeader: rect("#chiefAnswersClose").bottom <= header.bottom + 1,
    defaultsAbove: rect("#chiefAnswersDefaults").bottom <= header.top + 1,
    picksAbove: rect("#chiefAnswersPicks").bottom <= header.top + 1,
    sendBottomGap: dialog.getBoundingClientRect().bottom - rect("#chiefAnswersDone").bottom,
  };
}"""


def _assert_title_and_close_stay_pinned(page: Page, dialog) -> None:
    """On a short window the title and X stay at the top of the sheet while
    the defaults line and Clear all scroll away, and Send stays pinned."""
    original = page.viewport_size
    page.set_viewport_size({"width": original["width"], "height": 420})
    try:
        dialog.evaluate("d => { d.scrollTop = 0; }")
        expect(dialog.locator("#chiefAnswersPicks")).to_be_in_viewport()
        at_rest = stable_eval(dialog, _PINNED_GEOMETRY)
        assert at_rest["scrollTop"] == 0 and not at_rest["defaultsAbove"], at_rest
        dialog.evaluate("d => { d.scrollTop = d.scrollHeight; }")
        scrolled = stable_eval(dialog, _PINNED_GEOMETRY)
        assert scrolled["scrollTop"] > 50, f"the sheet did not scroll: {scrolled}"
        assert abs(scrolled["headerTop"]) <= 1, f"title row left the top: {scrolled}"
        assert scrolled["closeInHeader"], scrolled
        assert scrolled["defaultsAbove"] and scrolled["picksAbove"], scrolled
        assert -1 <= scrolled["sendBottomGap"] < 40, scrolled
        expect(dialog.locator("#chiefAnswersTitleText")).to_be_in_viewport()
        dialog.evaluate("d => { d.scrollTop = 0; }")
    finally:
        page.set_viewport_size(original)


def _assert_urls_are_tappable_links(page: Page, dialog) -> None:
    """Assert, at phone width, that only the http(s) addresses are links, the
    rest of the text is shown as written, and a tap opens a new tab."""
    projection = page.viewport_size
    page.set_viewport_size({"width": 390, "height": 844})
    detail = dialog.locator(".chief-answer").nth(1).locator(".chief-answer-detail")
    expect(detail).to_have_text(_DETAIL)
    expect(detail.locator("b")).to_have_count(0)
    link = detail.locator("a")
    expect(link).to_have_count(1)  # javascript: stays text
    expect(link).to_have_attribute("href", _PROPOSAL)  # the full stop is not part of it
    expect(dialog.locator(".tr-ask-question a")).to_have_attribute("href", "http://tabs.e2e.invalid")
    overflow = stable_eval(dialog.locator(".chief-answers-list"), "el => el.scrollWidth - el.clientWidth")
    assert overflow <= 0, f"a long address scrolls the sheet sideways by {overflow}px"

    pattern = "https://proposal.e2e.invalid/**"
    page.context.route(pattern, lambda route: route.fulfill(content_type="text/html", body="scored"))
    try:
        with page.expect_popup() as popup:
            link.click()
        expect(popup.value).to_have_url(_PROPOSAL)
        popup.value.close()
    finally:
        page.context.unroute(pattern)
    expect(dialog).to_be_visible()
    page.set_viewport_size(projection)


def _assert_chief_plan_rows_marked_answered(page: Page) -> None:
    """Assert the plan marks the two answered questions and leaves the skipped one."""
    rows = page.locator("#boardChiefPlan li.board-plan-waiting")
    expect(rows.nth(0)).to_contain_text("answered, waiting for the chief")
    expect(rows.nth(1)).to_contain_text("answered, waiting for the chief")
    expect(rows.nth(2)).not_to_contain_text("answered")


@pytest.mark.iphone
def test_answer_sheet_renders_questions_and_done_sends_one_message(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#1295: the sheet shows each question in file order (repo, linked ref,
    question, detail, the options with the recommended one labelled and
    already picked, Other on every item, an old text-only item as a free-text
    question) plus Anything else. The recommendation is no card and no star:
    the labelled option carries it, and an item whose recommendation marks
    no option keeps it as one quiet line. Anything else is the shared
    composer (mic + image, no Send of its own), and a pasted image uploads to
    the chief's session and rides the message as its path, as a Chat send
    carries it. Done hands the webapp exactly one message, composed from
    every answer, to type into the running chief; the sheet shows its
    Received row at once, a toast says so, and the card marks what this
    viewer answered. A web address in a question or its detail is a link
    that opens in a new tab. The title and X stay pinned while the sheet
    scrolls."""
    _mock_board(authed_page, _board_payload(with_chief=True))
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _LINKED_QUESTIONS)})
    ensured: dict = {}
    _mock_ensure(authed_page, ensured)
    posts = _capture_chief_input(authed_page)
    uploads = _mock_chief_upload(authed_page)
    served_journal, journal_stamps = journal.serve_journal(authed_page)
    with authed_page.expect_response(re.compile(r".*/api/status$")):
        _open_board(authed_page, base_url)
    journal.assert_new_entries(authed_page)

    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    dialog = authed_page.locator("#chiefAnswersDialog")
    expect(dialog).to_be_visible()
    blocks = dialog.locator(".chief-answer")
    expect(blocks).to_have_count(3)
    surface(authed_page, "board.answer-sheet")

    first, second, options, also = _assert_answer_sheet_questions(dialog, blocks)

    _assert_description_contrast(options.nth(0), "true")
    _assert_picks_toggle(dialog, options)
    done = _assert_prepick_is_an_answer(dialog, options)

    # Single-select: typing Other then tapping an option keeps only the pick.
    first.locator(".tr-ask-input").fill("maybe later")
    options.nth(0).click()
    expect(options.nth(0)).to_have_attribute("aria-pressed", "true")
    expect(first.locator(".tr-ask-input")).to_have_value("")
    # Multi-select: any number of picks, plus Other.
    second.locator(".tr-ask-opt").nth(0).click()
    second.locator(".tr-ask-opt").nth(1).click()
    second.locator(".tr-ask-input").fill("not   Friday")
    # The third is skipped.
    also_text = also.locator(".composer-input")
    also_text.fill("ship it tonight")
    expect(done).to_be_enabled()
    # A pasted image uploads to the chief's session, and its path lands in
    # the box as its own paragraph, exactly as the Chat composer appends it.
    assert _paste_image(authed_page, "#chiefAnswersAlso .composer-input")
    expect(also_text).to_have_value("ship it tonight\n\n" + _CHIEF_UPLOAD)
    assert len(uploads) == 1 and "inline=1" in uploads[0], uploads

    _assert_sheet_fits_viewport(authed_page, dialog)
    _assert_ref_link_targets(authed_page, dialog)
    _assert_urls_are_tappable_links(authed_page, dialog)
    _assert_title_and_close_stay_pinned(authed_page, dialog)

    stamped = len(journal_stamps)
    done.click()
    expect(authed_page.locator("#toast")).to_contain_text("Received")
    _expect_received(dialog, 1)
    # Answers keep the live chief that asked: the page never ensures (so
    # never restarts) it, the webapp types into the running one.
    assert ensured == {}, "answers must never ensure or restart the chief"
    assert posts == [{
        "data": (
            "Answers from the Board (2 of 3):\n"
            "1. [fleet-config#959] Approve the four plans? → Yes, all four (recommended) {id: q-plans}\n"
            "2. [repo-f] Which days work? → Mon, Wed; Other: not Friday {id: q-days}\n"
            "Skipped: 3\n"
            "Also: ship it tonight\n\n" + _CHIEF_UPLOAD
        ),
        "submit": True,
    }], posts

    _assert_chief_plan_rows_marked_answered(authed_page)
    # Answering is a look at the Board: the journal's new entries are now seen.
    journal.assert_a_look_quiets_the_card(authed_page, journal_stamps, stamped)
    journal.assert_a_seen_card_clears_itself(authed_page, base_url, served_journal, journal_stamps)
    journal.assert_unreadable_then_missing(authed_page, base_url, served_journal)


def _assert_remove_question_and_undo(page: Page, dialog, current: dict) -> None:
    """#1360: Remove question takes a question with an id off the plan on the version
    the sheet showed, hides its block and offers Undo in the sheet's toast; Undo puts
    it back. An id-less question has no Remove, and its Board row no swipe."""
    full = current["plan"]
    sent: list = []

    def answer(verb: str, reply: dict):
        def handle(route):
            sent.append((verb, route.request.post_data_json if verb == "dismiss" else None))
            current["plan"] = reply["plan"]
            route.fulfill(status=200, content_type="application/json", body=_json.dumps(reply))
        return handle

    gone = {**full, "updated_at": "2026-09-27T09:05:00Z", "waiting_on_owner": full["waiting_on_owner"][1:]}
    page.route(re.compile(r".*/api/board/questions/q-plans/dismiss$"),
               answer("dismiss", {"removed": "q-plans", "plan": gone}))
    page.route(re.compile(r".*/api/board/questions/q-plans/restore$"),
               answer("restore", {"restored": "q-plans", "plan": full}))
    rows = page.locator("#boardChiefPlan li.board-plan-waiting")
    expect(page.locator("#boardChiefPlan li.board-plan-waiting.has-swipe")).to_have_count(2)
    blocks = dialog.locator(".chief-answer")
    expect(blocks.nth(2).locator(".tr-ask-remove")).to_have_count(0)
    trash = blocks.nth(0).locator(".tr-ask-other .tr-ask-remove")
    # The trash ends the Other row, after the mic and paperclip, and a tap only arms it.
    expect(blocks.nth(0).locator(".chief-answer-remove")).to_have_count(0)
    expect(trash).to_have_attribute("aria-label", "Remove question")
    trash.click()
    expect(trash).to_have_attribute("aria-label", "Confirm delete")
    expect(trash).to_contain_text("Confirm delete")
    assert sent == [], sent
    # A tap elsewhere disarms it; the next tap arms it again.
    dialog.locator(".chief-answer").nth(0).locator(".tr-ask-input").click()
    expect(trash).to_have_attribute("aria-label", "Remove question")
    trash.click()
    expect(trash).to_have_attribute("aria-label", "Confirm delete")
    trash.click()
    expect(blocks.nth(0)).to_be_hidden()
    toast = dialog.locator("#chiefAnswersToast")
    expect(toast).to_contain_text("Question removed")
    expect(rows).to_have_count(2)
    toast.locator(".toast-action").click()
    expect(blocks.nth(0)).to_be_visible()
    expect(rows).to_have_count(3)
    assert sent == [("dismiss", {"updated_at": full["updated_at"]}), ("restore", None)], sent


def _assert_open_row_holds_the_rebuild(page: Page, current: dict) -> None:
    """#1651: a question row resting open on its swipe pane outlives the polls that
    would remove it; once it closes, the next poll draws the new plan."""
    rows = page.locator("#boardChiefPlan li.board-plan-waiting")
    expect(rows).to_have_count(3)
    rows.first.locator(".action-row-swipe-surface").evaluate("""el => {
        const box = el.getBoundingClientRect();
        const x = box.left + box.width / 2;
        const fire = (type, at) => el.dispatchEvent(new PointerEvent(type, {
            bubbles: true, pointerId: 7, pointerType: 'touch', isPrimary: true,
            clientX: at, clientY: box.top + box.height / 2 }));
        fire('pointerdown', x); fire('pointermove', x - 30); fire('pointermove', x - 60);
        fire('pointerup', x - 60);
    }""")
    full = current["plan"]
    current["plan"] = {**full, "updated_at": "2026-09-27T09:10:00Z",
                       "waiting_on_owner": full["waiting_on_owner"][1:]}
    # The second read proves the first one was drawn, or held.
    for _ in range(2):
        with page.expect_response(re.compile(r".*/api/board/chief-plan$")):
            pass
    expect(rows).to_have_count(3)
    assert rows.first.get_attribute("data-swipe") == "trailing"
    page.locator("#tabBoard").click()
    expect(rows).to_have_count(2)


def test_answer_sheet_with_no_chief_disables_done_and_says_why_an_attachment_failed(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """The answer sheet with no chief running (#1515 merged two tests that
    shared this boot and sheet open; no tap or layout is measured, so it runs
    on Chromium only).

    #1295: with no chief running there is nobody to send to — Done is
    disabled with a plain note, answers typed or not, and nothing is sent.

    #1354: with no chief there is no session to store an attachment on; the
    summary toast says so instead of a silent nothing.

    #1360: Remove question needs no chief and messages none."""
    _mock_board(authed_page, _board_payload(with_chief=False))
    current = {"plan": _plan_with(tmp_path, _QUESTIONS)}
    _route_plan_from(authed_page, current)
    posts = _capture_chief_input(authed_page)
    _open_board(authed_page, base_url)

    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    dialog = authed_page.locator("#chiefAnswersDialog")
    dialog.locator(".chief-answer").nth(2).locator(".tr-ask-input").fill("yes")
    expect(dialog.locator("#chiefAnswersDone")).to_be_disabled()
    expect(dialog.locator("#chiefAnswersNote")).to_have_text("Chief not running.")

    also = dialog.locator("#chiefAnswersAlso")
    also.locator(".composer-attach-input").set_input_files(files=[
        {"name": "e2e-stub-a.png", "mimeType": "image/png", "buffer": _PNG_1x1},
    ])
    expect(authed_page.locator("#toast")).to_have_text(
        "Uploaded 0 of 1 — 1 failed: e2e-stub-a.png (the chief is not running)")
    expect(also.locator(".composer-input")).to_have_value("")

    _assert_remove_question_and_undo(authed_page, dialog, current)
    dialog.locator("#chiefAnswersClose").click()
    _assert_open_row_holds_the_rebuild(authed_page, current)
    expect(dialog).to_be_hidden()
    assert posts == []


@pytest.mark.iphone
def test_answer_sheet_attach_shows_progress_and_names_a_failure(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#1354: the answer sheet's field composer is the same composer.js, so a
    multi-file pick there shows "Uploading N of M" too, and a failed file is
    named in the one summary toast."""
    _mock_board(authed_page, _board_payload(with_chief=True))
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    held = HeldUploads(authed_page, re.compile(r".*/api/claude-code/sessions/s-chief/image(?:\?.*)?$"))
    _open_board(authed_page, base_url)

    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    dialog = authed_page.locator("#chiefAnswersDialog")
    expect(dialog).to_be_visible()
    also = dialog.locator("#chiefAnswersAlso")
    also.locator(".composer-attach-input").set_input_files(files=[
        {"name": "e2e-stub-a.png", "mimeType": "image/png", "buffer": _PNG_1x1},
        {"name": "e2e-stub-b.png", "mimeType": "image/png", "buffer": _PNG_1x1},
    ])
    held.wait_for(1)
    expect(also.locator(".composer-upload-status")).to_have_text("Uploading 1 of 2 · e2e-stub-a.png")
    expect(also.locator(".composer-image .composer-upload-count")).to_have_text("1/2")
    held.ok(0, _CHIEF_UPLOAD)
    held.wait_for(2)
    held.fail(1, "file exceeds 12 MB")

    expect(also.locator(".composer-upload-status")).to_be_hidden()
    expect(authed_page.locator("#toast")).to_have_text(
        "Uploaded 1 of 2 — 1 failed: e2e-stub-b.png (file exceeds 12 MB)")
    expect(also.locator(".composer-input")).to_have_value(_CHIEF_UPLOAD)


@pytest.mark.iphone
def test_answer_sheet_busy_image_tap_cancels_the_upload(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#1413: the chief's composer cancels a hung upload as the session
    composer does — a tap on the busy image button aborts it and drops the
    rest of the pick, and the next pick reaches the chief without a reload."""
    _mock_board(authed_page, _board_payload(with_chief=True))
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    held = HeldUploads(authed_page, re.compile(r".*/api/claude-code/sessions/s-chief/image(?:\?.*)?$"))
    _open_board(authed_page, base_url)

    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    also = authed_page.locator("#chiefAnswersDialog #chiefAnswersAlso")
    also.locator(".composer-attach-input").set_input_files(files=[
        {"name": "e2e-stub-a.png", "mimeType": "image/png", "buffer": _PNG_1x1},
        {"name": "e2e-stub-b.png", "mimeType": "image/png", "buffer": _PNG_1x1},
    ])
    held.wait_for(1)
    image = also.locator(".composer-image")
    expect(image).to_have_attribute("aria-label", "Cancel upload")

    image.click()

    expect(authed_page.locator("#toast")).to_have_text("Upload cancelled")
    expect(image).not_to_have_attribute("aria-busy", "true")
    expect(also.locator(".composer-upload-status")).to_be_hidden()
    expect(also.locator(".composer-input")).to_have_value("")
    expect(authed_page.locator("#chiefAnswersDialog")).to_be_visible()
    assert held.count == 1, "the dropped file must never be requested"

    also.locator(".composer-attach-input").set_input_files(files=[
        {"name": "e2e-stub-c.png", "mimeType": "image/png", "buffer": _PNG_1x1},
    ])
    held.wait_for(2)
    held.ok(1, _CHIEF_UPLOAD)
    expect(also.locator(".composer-input")).to_have_value(_CHIEF_UPLOAD)


# One question beyond the shared ones: a multi-select with two recommended options.
_WITH_MULTI = _QUESTIONS + [
    {"id": "q-multi", "text": "Which apps?", "question": "Which apps?", "multi": True,
     "options": [{"label": "A", "recommended": True}, {"label": "B"},
                 {"label": "C", "recommended": True}]},
]


def open_sheet_with_answer(page: Page, base_url: str, tmp_path, length: int | None) -> None:
    """Open the answer sheet and, given *length*, type that many characters into the first Other field."""
    _mock_board(page, _board_payload(with_chief=True))
    _route_plan_from(page, {"plan": _plan_with(tmp_path, _WITH_MULTI)})
    with page.expect_response(re.compile(r".*/api/status$")):
        _open_board(page, base_url)
    page.locator("#boardChiefPlan .board-plan-answer").click()
    if length is None:
        return
    field = page.locator("#chiefAnswersDialog .chief-answer").nth(0).locator(".tr-ask-input")
    field.fill(("word " * (length // 5 + 1))[:length].strip() + "x")


def test_done_alone_sends_the_recommendations_and_a_long_answer_is_kept_whole(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#2382: a sheet the owner agrees with is one tap. Each recommended option starts picked
    (every recommended one on a multi-select, none where the recommendation marks no option), so
    Done straight after opening sends them all in one message; the rest go as skipped.

    A dictated answer is not cut at 500: 5,000 characters stay in the field and ride the one
    message whole, with no limit line far from the cap. Near the cap the field says how many
    characters are left, before Done.

    Done says only that the webapp received the answers, never that the chief read them: whether
    it did is the message's own row, which a later send never resends."""
    posts = _capture_chief_input(authed_page)
    _mock_ensure(authed_page, {})
    open_sheet_with_answer(authed_page, base_url, tmp_path, None)
    dialog = authed_page.locator("#chiefAnswersDialog")
    expect(dialog.locator(".chief-answer")).to_have_count(4)
    dialog.locator("#chiefAnswersDone").click()
    expect(authed_page.locator("#toast")).to_contain_text("Received")
    assert posts == [{
        "data": (
            "Answers from the Board (2 of 4):\n"
            "1. [fleet-config#959] Approve the four plans? → Yes, all four (recommended) {id: q-plans}\n"
            "4. Which apps? → A (recommended), C (recommended) {id: q-multi}\n"
            "Skipped: 2, 3"
        ),
        "submit": True,
    }], posts

    # #1025: the button names what it does while something is unsent; the
    # two skipped questions get answers, and with everything sent it reads
    # Close and is live (the corner X is not the only way out), sends nothing
    # more, and leaves the sent answers tracked on the Board.
    done = dialog.locator("#chiefAnswersDone")
    expect(done).to_have_text("Send answers")
    dialog.locator(".chief-answer").nth(0).locator(".tr-ask-input").fill("later")
    dialog.locator(".chief-answer").nth(1).locator(".tr-ask-input").fill("both")
    done.click()
    expect(dialog.locator(".chief-answer")).to_have_count(0)
    expect(done).to_have_text("Close")
    expect(done).to_be_enabled()
    expect(dialog.locator("#chiefAnswersNote")).to_contain_text("Closing keeps tracking")
    done.click()
    expect(dialog).to_be_hidden()
    assert len(posts) == 2, "Close must send nothing"
    authed_page.locator("#boardRefresh").click()
    expect(authed_page.locator("#boardChiefPlan .answer-job")).not_to_have_count(0)

    authed_page.reload()
    open_sheet_with_answer(authed_page, base_url, tmp_path, 5000)
    field = dialog.locator(".chief-answer").nth(0).locator(".tr-ask-input")
    assert len(field.input_value()) == 5000
    count = dialog.locator(".chief-answer").nth(0).locator(".tr-ask-count")
    expect(count).to_be_hidden()

    dialog.locator("#chiefAnswersDone").click()
    expect(authed_page.locator("#toast")).to_contain_text("Received")
    sent = posts[2]["data"]
    assert ("word " * 1001)[:4999].strip() + "x" in sent, "the 5,000-character answer must arrive whole"

    authed_page.reload()
    open_sheet_with_answer(authed_page, base_url, tmp_path, 19500)
    expect(count).to_have_text("500 characters left")
    dialog.locator("#chiefAnswersDone").click()
    expect(authed_page.locator("#toast")).to_contain_text("Received")
    assert len(posts) == 4, "an unconfirmed answer must never be resent by itself"
