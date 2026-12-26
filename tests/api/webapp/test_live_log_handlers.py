"""A test process keeps its log handlers off the checkout's live ``webapp/`` logs."""

from __future__ import annotations

import logging
from pathlib import Path

from app.webapp import observability

_LIVE_LOG_DIR = Path(__file__).resolve().parents[3] / "webapp"


def _live_handlers() -> list[str]:
    """Every file handler in this process that writes under the live log folder."""
    loggers = [logging.getLogger(), *map(logging.getLogger, list(logging.Logger.manager.loggerDict))]
    return sorted(
        {
            f"{log.name}: {handler.baseFilename}"
            for log in loggers
            for handler in log.handlers
            if isinstance(handler, logging.FileHandler)
            and _LIVE_LOG_DIR in Path(handler.baseFilename).resolve().parents
        }
    )


def test_no_live_log_handler_is_attached(webapp_client):
    """``webapp_client`` runs ``create_app()``; the executor's two are asked for by name."""
    observability.ensure_chief_events_log_handler()
    observability.ensure_scheduler_log_handler()
    assert _live_handlers() == []
