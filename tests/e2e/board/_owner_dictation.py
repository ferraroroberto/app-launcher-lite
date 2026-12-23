"""Dictating into an owner check's Other fills that field alone, and the answer sends.

Run from the WAV dictation test, as `chat/_question_card_dictation.py` is."""

from __future__ import annotations

from playwright.sync_api import Page, expect

from tests import fake_speech_backend
from tests.e2e.board._chief_support import _expect_received
from tests.e2e.board.test_owner_checks_board import _open_owner_board


def check_an_owner_check_takes_a_dictated_answer(page: Page, base_url: str) -> None:
    answers, _ = _open_owner_board(page, base_url)
    page.locator('#boardColYours .board-owner-group[data-group="validate_to_close"] .board-owner-answer-group').click()
    dialog = page.locator("#chiefAnswersDialog")
    check = dialog.locator('[data-key="owner:demo#9"]')
    mic = check.locator(".tr-ask-mic")
    expect(mic).to_be_enabled()
    mic.click()
    expect(mic).to_have_attribute("aria-pressed", "true")
    # The take needs some audio in it; the fake microphone plays a steady tone.
    page.wait_for_timeout(800)
    mic.click()
    expect(check.locator(".tr-ask-input")).to_have_value(fake_speech_backend.TRANSCRIPT)
    expect(dialog.locator('[data-key="owner:demo#11"] .tr-ask-input')).to_have_value("")
    dialog.locator("#chiefAnswersDone").click()
    _expect_received(dialog, 2)
    assert answers == [[{"ref": "demo#9", "kind": "validate-after", "answer": "problem",
                         "text": fake_speech_backend.TRANSCRIPT}]], answers
