"""Chat question card dictation: each question in an agent's card has its own
mic, the Board answer sheet's, and a take fills only that question's field.

Run from the WAV dictation test, which owns the fake microphone and the fake
speech backend this needs; the caller has speech on and pointed at that fake."""

from __future__ import annotations

from playwright.sync_api import Page, expect

from tests import fake_speech_backend
from tests.e2e.chat._question_card import _ask, _field
from tests.e2e.chat._support import _boot, _open_chat, _tick
from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS

_FORM = [
    _field("Name", "text", [], ""),
    _field("Dish", "single", ["Pizza", "Soup"], []),
]


def check_each_question_dictates_into_its_own_field(page: Page, base_url: str) -> None:
    tr = _boot(page, base_url)
    _open_chat(page)
    tr.append(_ask("call_dictate", 300, _FORM))
    _tick(page, tr)
    card = page.locator('#transcriptList .tr-ask-item[data-call-id="call_dictate"]')
    sections = card.locator(".tr-ask-q")
    expect(sections).to_have_count(2, timeout=OVERLAY_OPEN_MS)
    expect(card.locator(".tr-ask-mic")).to_have_count(2)
    name, dish = (sections.nth(i).locator(".tr-ask-input") for i in (0, 1))

    mic = sections.nth(1).locator(".tr-ask-mic")
    mic.click()
    expect(mic).to_have_attribute("aria-pressed", "true")
    # The take needs some audio in it; the fake microphone plays a steady tone.
    page.wait_for_timeout(800)
    mic.click()
    expect(dish).to_have_value(fake_speech_backend.TRANSCRIPT)
    expect(name).to_have_value("")
    # The dictated text is the draft: on a single choice it is the answer.
    expect(card.locator(".tr-ask-submit")).to_be_enabled()
