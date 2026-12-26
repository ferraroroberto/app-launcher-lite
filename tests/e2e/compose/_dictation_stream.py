"""Streamed dictation against a fake hub, run from the WAV dictation test's setup.

The fake answers ``/audio/health`` as a local hub does, so each take opens a
streamed session: PCM chunks go up while it records, a partial transcript is
in the textarea before the take stops, and the finish settles it with no
single-shot upload. A take whose chunk never lands even after its retries is
sent whole to ``/api/transcribe`` instead, so its text misses nothing. With
Settings > Performance > Live dictation streaming off, a take opens no session
at all and goes up whole at Stop.
"""

from __future__ import annotations

import contextlib
import re
import time

from playwright.sync_api import Error as PlaywrightError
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
        expect(page.locator("#toast")).to_have_text("Transcribed")
        assert not posts, "a streamed take also sent a single-shot upload"
        # At least one partial and the finish, each the take so far as the portable WAV.
        assert len(uploads) >= 2, f"{len(uploads)} transcription(s) for a streamed take"
        assert all(fake_speech_backend.is_strict_wav(u) for u in uploads)

        check_session_off_the_tap_path(page, console, uploads)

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

        check_streaming_switch(page, base_url, auth_token, console)
    finally:
        set_speech(base_url, auth_token, speech_streaming_enabled=True)
        serve.close()


# Keeps every microphone stream the page opens from here on.
_WATCH_MIC = """() => {
  window.__micStreams = [];
  const md = navigator.mediaDevices;
  const real = md.getUserMedia.bind(md);
  md.getUserMedia = async (c) => { const s = await real(c); window.__micStreams.push(s); return s; };
}"""

# True once every track of every watched microphone stream has ended.
_MIC_RELEASED = "() => window.__micStreams.length > 0 && window.__micStreams.every(s => s.getTracks().every(t => t.readyState === 'ended'))"


def _hold_session_create(page: Page) -> list:
    """Hold every streamed-session create unanswered until the test continues it."""
    held: list = []
    page.route("**/api/transcribe/sessions", lambda route: held.append(route))
    return held


def check_session_off_the_tap_path(page: Page, console: list, uploads: list) -> None:
    """A tap records at once, whatever the speech backend is doing.

    The session create is held unanswered while the take records: the mic is
    already recording and no chunk has gone up. Once the create answers, the
    audio recorded meanwhile goes up first, so the take the server transcribes
    starts at the tap. A take stopped while its create is still unanswered goes
    up whole as one upload, releases the microphone, and a tap while that upload
    is in flight still cancels it.
    """
    chunks: list = []
    uploading: list = []
    page.on("request", lambda r: chunks.append(r.url) if "/chunk?seq=" in r.url else None)
    held = _hold_session_create(page)
    try:
        page.evaluate("() => { document.getElementById('e2eDictationText').value = ''; }")
        console.clear()
        page.evaluate("() => window.__dictation.toggle()")
        page.wait_for_function("() => window.__dictation.isRecording()")
        started = time.monotonic()
        wait_until(page, lambda: bool(held), "the take's session create")
        # Audio the take records while its session is still opening.
        page.wait_for_timeout(1500)
        assert not chunks, "a chunk went up before the take's session opened"
        before = len(uploads)
        held.pop().continue_()
        expect(page.locator(FIELD)).to_have_value(fake_speech_backend.TRANSCRIPT)
        with page.expect_response("**/finish") as finished:
            recorded = time.monotonic() - started
            page.evaluate("() => window.__dictation.toggle()")
        assert finished.value.ok, f"the late-opened take finished HTTP {finished.value.status}"
        page.wait_for_function("() => !window.__dictation.isBusy()")
        assert len(uploads) > before, "the late-opened take never reached the backend"
        seconds = (len(uploads[-1]) - 44) / 32000
        # The capture starts a beat after the recording state, so allow that beat.
        assert seconds >= recorded - 0.6, \
            f"the audio recorded before the session opened was lost: {seconds:.2f}s of {recorded:.2f}s sent"
        timing = next((line for line in console if "timing from tap:" in line and "streamed" in line), None)
        assert timing, "the take logged no timing line"
        # The recorder starts at the mic grant, with the session create still unanswered.
        steps = {name: int(ms) for name, ms in re.findall(r"(mic|recording) (\d+) ms", timing)}
        assert steps.get("recording", 10**6) - steps.get("mic", 0) <= 25, \
            f"recording did not start at the mic grant: {timing}"

        # Stopped while the create is still unanswered: one upload of the whole take.
        page.evaluate(_WATCH_MIC)
        page.evaluate("() => { document.getElementById('e2eDictationText').value = ''; }")
        console.clear()
        page.evaluate("() => window.__dictation.toggle()")
        page.wait_for_function("() => window.__dictation.isRecording()")
        wait_until(page, lambda: bool(held), "the second take's session create")
        page.wait_for_timeout(800)
        with page.expect_request("**/api/transcribe") as upload:
            page.evaluate("() => window.__dictation.toggle()")
        assert b'filename="recording.wav"' in (upload.value.post_data_buffer or b"")
        page.wait_for_function("() => !window.__dictation.isBusy()")
        expect(page.locator(FIELD)).to_have_value(fake_speech_backend.TRANSCRIPT)
        assert any("still opening at the stop" in line for line in console), "the stop did not drop the open"
        assert page.evaluate(_MIC_RELEASED), "the microphone stayed open after the take"

        # A tap while that single upload is in flight cancels it.
        page.route("**/api/transcribe", lambda route: uploading.append(route))
        console.clear()
        page.evaluate("() => window.__dictation.toggle()")
        page.wait_for_function("() => window.__dictation.isRecording()")
        wait_until(page, lambda: len(held) >= 2, "the third take's session create")
        page.wait_for_timeout(300)
        page.evaluate("() => window.__dictation.toggle()")
        wait_until(page, lambda: bool(uploading), "the third take's upload")
        page.evaluate("() => window.__dictation.toggle()")
        page.wait_for_function("() => !window.__dictation.isBusy()")
        assert any("cancelled the take that was still finalizing" in line for line in console), \
            "a tap while uploading did not cancel"
        assert page.evaluate(_MIC_RELEASED), "the microphone stayed open after a cancelled take"
    finally:
        page.unroute("**/api/transcribe")
        page.unroute("**/api/transcribe/sessions")
        for route in held + uploading:
            # The page already gave up on this request, so the route may be gone.
            with contextlib.suppress(PlaywrightError):
                route.abort()


# Re-reads GET /api/config into the page, as a save in Settings does.
_REFRESH_CONFIG = """async () => {
  const hit = performance.getEntriesByType('resource').find(e => /\\/claude-options\\.js/.test(e.name));
  const mod = await import(hit ? hit.name : '/static/settings/claude-options.js');
  await mod.fetchConfig();
}"""


def _set_streaming(page: Page, base_url: str, auth_token: str, on: bool) -> None:
    set_speech(base_url, auth_token, speech_streaming_enabled=on)
    page.evaluate(_REFRESH_CONFIG)


def check_streaming_switch(page: Page, base_url: str, auth_token: str, console: list) -> None:
    """Settings > Performance > Live dictation streaming, against the same fake hub.

    Turned off mid-take, the running take still finishes streamed; the next
    take opens no session and no events stream and lands the whole-file text.
    """
    page.evaluate("() => { document.getElementById('e2eDictationText').value = ''; }")
    page.evaluate("() => window.__dictation.toggle()")
    page.wait_for_function("() => window.__dictation.isRecording()")
    expect(page.locator(FIELD)).to_have_value(fake_speech_backend.TRANSCRIPT)
    _set_streaming(page, base_url, auth_token, False)
    with page.expect_response("**/finish") as finished:
        page.evaluate("() => window.__dictation.toggle()")
    assert finished.value.ok, f"a take streaming when the switch went off finished HTTP {finished.value.status}"
    page.wait_for_function("() => !window.__dictation.isBusy()")
    expect(page.locator(FIELD)).to_have_value(fake_speech_backend.TRANSCRIPT)

    streamed: list = []
    page.on("request", lambda r: streamed.append(r.url) if "/api/transcribe/sessions" in r.url else None)
    page.evaluate("() => { document.getElementById('e2eDictationText').value = ''; }")
    console.clear()
    page.evaluate("() => window.__dictation.toggle()")
    page.wait_for_function("() => window.__dictation.isRecording()")
    # The take needs some audio in it; the fake microphone plays a steady tone.
    page.wait_for_timeout(800)
    with page.expect_request("**/api/transcribe") as upload:
        page.evaluate("() => window.__dictation.toggle()")
    assert b'filename="recording.wav"' in (upload.value.post_data_buffer or b"")
    page.wait_for_function("() => !window.__dictation.isBusy()")
    expect(page.locator(FIELD)).to_have_value(fake_speech_backend.TRANSCRIPT)
    assert not streamed, f"streaming off still asked for a streamed take: {streamed}"
    assert any("streaming is off in Settings" in line for line in console), "the take did not say why it went single-shot"
