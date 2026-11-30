"""The Settings speech walk skips browser conversion only where the engine cannot
do it. The gate never runs that walk on WebKit, so the condition is pinned here."""

from __future__ import annotations

import warnings
from unittest.mock import MagicMock

import pytest

from tests.e2e.settings import _speech


@pytest.mark.parametrize("platform, engine, has_web_audio, converts", [
    ("win32", "webkit", False, False),
    ("win32", "webkit", True, True),
    ("win32", "chromium", False, True),
    ("darwin", "webkit", False, True),
])
def test_conversion_walks_are_skipped_only_on_windows_webkit_without_web_audio(
    monkeypatch: pytest.MonkeyPatch, platform: str, engine: str, has_web_audio: bool, converts: bool
) -> None:
    walks = MagicMock()
    for name in ("walk_kept_take_converts_in_the_browser",
                 "walk_kept_phone_take_transcribes_and_failures_say_why"):
        monkeypatch.setattr(_speech, name, getattr(walks, name))
    monkeypatch.setattr(_speech.sys, "platform", platform)
    page = MagicMock()
    page.context.browser.browser_type.name = engine
    page.evaluate.return_value = has_web_audio

    with warnings.catch_warnings(record=True) as raised:
        warnings.simplefilter("always")
        _speech.walk_browser_conversion(page, "http://app", "token")

    assert len(walks.method_calls) == (2 if converts else 0)
    assert any("no Web Audio" in str(w.message) for w in raised) is not converts
