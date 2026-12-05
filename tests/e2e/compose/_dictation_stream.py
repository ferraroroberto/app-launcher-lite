"""Streamed dictation against a fake hub, run from the WAV dictation test's setup.

The fake answers ``/audio/health`` as a local hub does, so each take opens a
streamed session: PCM chunks go up while it records, a partial transcript is
in the textarea before the take stops, and the finish settles it with no
single-shot upload. A take whose chunk never lands even after its retries is
sent whole to ``/api/transcribe`` instead, so its text misses nothing.
"""

from __future__ import annotations

from playwright.sync_api import Page, expect

from tests import fake_speech_backend
from tests.e2e.fixtures.waits import wait_until
from tests.e2e.settings._speech import set_speech

FIELD = "#e2eDictationText"


def _single_shot_posts(page: Page) -> list:
    posts: list = []
    page.on("request", lambda r: posts.append(r) if r.method == "POST" and r.url.endswith("/api/transcribe") else None)
    return posts


def check_streamed_dictation(page: Page, base_url: str, auth_token: str, console: list) -> None:
    """Stream two takes through a fake hub; the caller restores its own endpoint."""
    serve = fake_speech_backend.serve(streams=True)
    hub_url, uploads = next(serve)
    set_speech(base_url, auth_token, speech_enabled=True, speech_base_url=hub_url)
    try:
        posts = _single_shot_posts(page)
        page.evaluate("() => { document.getElementById('e2eDictationText').value = ''; }")
        console.clear()
        page.evaluate("() => window.__dictation.toggle()")
        page.wait_for_function("() => window.__dictation.isRecording()")
        # A partial lands while the take is still recording.
        expect(page.locator(FIELD)).to_have_value(fake_speech_backend.TRANSCRIPT)
        assert page.evaluate("() => window.__dictation.isRecording()"), "the text came only after the stop"
        assert any("streaming this take" in line for line in console), "the take did not stream"
        with page.expect_response("**/finish") as finished:
            page.evaluate("() => window.__dictation.toggle()")
        assert finished.value.ok, f"the streamed finish answered HTTP {finished.value.status}"
        page.wait_for_function("() => !window.__dictation.isBusy()")
        expect(page.locator(FIELD)).to_have_value(fake_speech_backend.TRANSCRIPT)
        assert not posts, "a streamed take also sent a single-shot upload"
        # At least one partial and the finish, each the take so far as the portable WAV.
        assert len(uploads) >= 2, f"{len(uploads)} transcription(s) for a streamed take"
        assert all(fake_speech_backend.is_strict_wav(u) for u in uploads)

        # The second chunk fails every retry: the whole take goes in one upload.
        page.route("**/chunk?seq=1", lambda route: route.fulfill(status=502, body="busy"))
        page.evaluate("() => { document.getElementById('e2eDictationText').value = ''; }")
        console.clear()
        page.evaluate("() => window.__dictation.toggle()")
        page.wait_for_function("() => window.__dictation.isRecording()")
        wait_until(page, lambda: any("(attempt 3/3)" in line for line in console),
                   "the second chunk's last retry", timeout_ms=10_000)
        with page.expect_request("**/api/transcribe") as upload:
            page.evaluate("() => window.__dictation.toggle()")
        assert b'filename="recording.wav"' in (upload.value.post_data_buffer or b"")
        page.wait_for_function("() => !window.__dictation.isBusy()")
        expect(page.locator(FIELD)).to_have_value(fake_speech_backend.TRANSCRIPT)
        assert any("never reached the server" in line for line in console), "the lost chunk was not noticed"
        page.unroute("**/chunk?seq=1")
    finally:
        serve.close()
