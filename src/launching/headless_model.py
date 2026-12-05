"""The ``--model`` of a headless Copilot run, resolved here for every such run.

A run with no ``--model`` spends whatever model the Copilot CLI saved on this computer, so a
headless run always names one: the caller's, else the saved ``copilot_model``, else
``DEFAULT_COPILOT_MODEL``. A launcher session does not come through here: an empty
``copilot_model`` there means "no ``--model``".

Stdlib only, the config loader included: the Copilot side (``copilot/``) imports this under
any Python 3.
"""

from __future__ import annotations

import logging

from src.webapp_config import load_webapp_config
from src.webapp_settings.values import DEFAULT_COPILOT_MODEL

logger = logging.getLogger(__name__)


def _named(model: str) -> str:
    """The model id ``model`` names, "" for unset or the "default" sentinel."""
    text = str(model or "").strip()
    return "" if text == "default" else text


def _saved_model() -> str:
    """The saved ``copilot_model`` as the app reads it, "" when unset or the settings are refused."""
    try:
        return _named(load_webapp_config().copilot_model)
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("⚠️ saved settings not usable (%s); using %s", type(exc).__name__, DEFAULT_COPILOT_MODEL)
        return ""


def headless_model(requested: str = "") -> str:
    """The model id a headless run passes as ``--model``; never empty."""
    return _named(requested) or _saved_model() or DEFAULT_COPILOT_MODEL
