"""Readers for the ``webapp_config.json`` fields whose annotation does not describe them.

:func:`src.webapp_config.load_webapp_config` reads every other field generically.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List

from src import request_timing
from src.data_structure import default_rows
from src.launching.presets import load_launch_presets

logger = logging.getLogger(__name__)


def _load_secrets(raw: dict) -> Dict[str, str]:
    """``secrets``, honouring the legacy ``webhook_secrets`` key.

    The block holds every ``Job.env`` value, but it began as webhook secrets
    only, and old config files in the wild still spell it that way.
    """
    return {
        str(key): str(value)
        for key, value in (
            raw.get("secrets") or raw.get("webhook_secrets") or {}
        ).items()
    }


def _load_api_tokens(raw: dict) -> list:
    """``api_tokens`` — a list of *records*, not of strings, and a malformed
    entry is dropped rather than stringified: a half-written token record can
    only ever fail closed."""
    return [
        dict(token)
        for token in (raw.get("api_tokens") or [])
        if isinstance(token, dict)
    ]


def _load_data_structure(raw: dict) -> list:
    """``data_structure`` — a list of *records*, whose fields ``src.data_structure``
    checks when used. An empty list reads as unset, like every list setting."""
    rows = raw.get("data_structure")
    kept = [dict(row) for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    return kept or default_rows()


def _load_documents(raw: dict) -> list:
    """``documents`` — a list of *records*; a non-object entry is dropped here
    and ``src.documents`` checks each record's fields when it is used."""
    return [
        dict(entry)
        for entry in (raw.get("documents") or [])
        if isinstance(entry, dict)
    ]


def _load_team_mirrors(raw: dict) -> list:
    """``team_mirrors`` — a list of records, like ``documents``; ``src.team_mirror.links`` checks each one."""
    return [dict(entry) for entry in (raw.get("team_mirrors") or []) if isinstance(entry, dict)]


def _load_chief_lane_models(raw: dict) -> Dict[str, str]:
    """``chief_lane_models`` — tier to model id; anything that is not an object maps nothing."""
    value = raw.get("chief_lane_models")
    if not isinstance(value, dict):
        return {}
    return {str(tier): model.strip() for tier, model in value.items() if isinstance(model, str)}


def _load_request_budgets(raw: dict) -> Dict[str, List[float]]:
    """``request_budgets`` — only the usable classes; a dropped one is logged, never fatal."""
    kept, dropped = request_timing.clean_overrides(raw.get("request_budgets"))
    for reason in dropped:
        logger.warning(f"⚠️  request_budgets ignored: {reason}")
    return kept


#: Fields whose on-disk shape can't be derived from the annotation alone.
#: Everything else is handled by the generic loop in
#: :func:`src.webapp_config.load_webapp_config`, so a new setting is declared
#: once, on ``WebappConfig``, and both directions follow it.
CUSTOM_LOADERS: Dict[str, Callable[[dict], Any]] = {
    "secrets": _load_secrets,
    "api_tokens": _load_api_tokens,
    "data_structure": _load_data_structure,
    "documents": _load_documents,
    "team_mirrors": _load_team_mirrors,
    "launch_presets": load_launch_presets,
    "request_budgets": _load_request_budgets,
    "chief_lane_models": _load_chief_lane_models,
}
