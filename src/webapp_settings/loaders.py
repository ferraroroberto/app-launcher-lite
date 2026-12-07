"""How each :class:`src.webapp_config.WebappConfig` field is read from the parsed
JSON: the generic per-field cast, and a custom loader for every field whose
on-disk shape its annotation alone cannot describe.
"""

from __future__ import annotations

import json
import logging
from dataclasses import MISSING
from typing import Any, Callable, Dict, List

from src import request_timing
from src.data_structure import default_rows
from src.launching.presets import load_launch_presets
from src.team_os.sources import load_skill_sources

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


def retention_problem(raw: dict) -> str:
    """Why ``session_retention_days`` as authored is no window; ``""`` when it
    is one or the key is absent.

    Stricter than the generic cast on purpose: this setting deletes, so a value
    must never turn into a number of days the owner did not write (``null`` to
    the default, ``true`` to 1).
    """
    if "session_retention_days" not in raw:
        return ""
    value = raw["session_retention_days"]
    if type(value) is int and value >= 0:
        return ""
    return (
        "session_retention_days must be a whole number of days, 0 or more; "
        f"got {json.dumps(value)}"
    )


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
#: :func:`src.webapp_config.load_webapp_config` through :func:`load_field`, so a new setting is declared
#: once, on ``WebappConfig``, and both directions follow it.
_CUSTOM_LOADERS: Dict[str, Callable[[dict], Any]] = {
    "secrets": _load_secrets,
    "api_tokens": _load_api_tokens,
    "data_structure": _load_data_structure,
    "documents": _load_documents,
    "team_mirrors": _load_team_mirrors,
    "launch_presets": load_launch_presets,
    "skill_sources": load_skill_sources,
    "request_budgets": _load_request_budgets,
    "chief_lane_models": _load_chief_lane_models,
}


def _coerce(value: Any, annotation: Any, default: Any) -> Any:
    """Cast one raw JSON value to the type its dataclass field declares.

    ``from __future__ import annotations`` is active, so a field's ``type``
    arrives as the *string* ``"str"`` / ``"int"`` / ``"bool"`` / ``"list"``;
    both spellings are accepted so this keeps working if that import ever
    goes away. An unusable number falls back to the declared default rather
    than raising — a hand-edited config with a null in an int field
    shouldn't take the whole webapp down. Unknown annotations pass through
    untouched; those are the ones that belong in ``_CUSTOM_LOADERS``.
    """
    if annotation in (str, "str"):
        return str(value)
    if annotation in (bool, "bool"):
        # A hand-edited config's non-boolean value (e.g. the string
        # ``"false"``, truthy under `bool()`) or an unusable null (were it
        # ever to reach here) falls back to the declared default rather
        # than being coerced by truthiness — matching the int
        # branch's discipline just below.
        return value if isinstance(value, bool) else default
    if annotation in (int, "int"):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default
    if annotation in (float, "float"):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    if annotation in (list, "list"):
        return [str(item) for item in value]
    return value


def load_field(spec, raw: dict) -> Any:
    """Read one :class:`~src.webapp_config.WebappConfig` field out of the parsed JSON.

    Two default disciplines, both inherited from the per-field block this
    replaced and both derivable from the field itself:

    - A ``default_factory`` field (every path-ish setting, plus the list and
      dict ones) treats *any* falsy on-disk value as absent and re-derives
      the default — an empty ``projects_dir`` means "you never set one", not
      "scan the filesystem root".
    - A literal-default field keeps a falsy value as authored, because that
      is how features here are switched off: ``speech_enabled: false``
      hides the 🎤 button, an empty ``auth_token`` disables the bearer gate.

    Collapsing the two would silently re-enable whatever the user turned off,
    so the distinction is load-bearing rather than incidental. An explicit
    JSON ``null`` is the one falsy value treated as absent everywhere: it is
    never a meaningful "off" for any setting here (``""`` and ``0`` are), and
    the old per-field block turned it into ``"None"`` or a ``TypeError``
    depending on the field.
    """
    custom = _CUSTOM_LOADERS.get(spec.name)
    if custom is not None:
        return custom(raw)
    if spec.default_factory is not MISSING:  # type: ignore[misc]
        default = spec.default_factory()
        value = raw.get(spec.name)
        return _coerce(value, spec.type, default) if value else default
    default = spec.default
    value = raw.get(spec.name, default)
    if value is None:
        return default
    return _coerce(value, spec.type, default)
