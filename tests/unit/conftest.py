"""Fixtures shared across the unit suite's directories."""

from __future__ import annotations

import logging
from typing import Callable

import pytest

_SCAN_LOGGER = "src.ports_scan"


@pytest.fixture
def scan_reason(caplog: pytest.LogCaptureFixture) -> Callable[[], str]:
    """``scan_reason()`` is what the listener scan logged in this test, for an assertion message.

    A scan that cannot be read shows up further on as a ``None`` or a refusal, and a machine only
    the nightly reaches leaves nothing but the failure message, so the reason has to be in it.
    """
    caplog.set_level(logging.INFO, logger=_SCAN_LOGGER)

    def _logged() -> str:
        lines = [r.getMessage() for r in caplog.records if r.name == _SCAN_LOGGER]
        return "\n".join(dict.fromkeys(lines)) or "the listener scan logged no unknown"

    return _logged


@pytest.fixture(autouse=True)
def _no_chief_event_lines_in_the_real_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test's failing throwaway Job must not write into this checkout's ``chief-events.log``.

    The executor attaches the file handler itself, and one attached by an earlier test's
    ``create_app()`` would still sit on the package logger, so both are taken away here.
    """
    from app.webapp import observability  # noqa: PLC0415 - only the unit suite needs the swap

    monkeypatch.setattr(observability, "ensure_chief_events_log_handler", lambda: None)
    monkeypatch.setattr(logging.getLogger("src.chief"), "handlers", [])
