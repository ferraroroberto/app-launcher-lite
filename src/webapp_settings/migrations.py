"""Legacy ``config/webapp_config.json`` keys carried to their current shape, in
memory, before :func:`src.webapp_config.load_webapp_config` reads the fields.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict

from src.chief import copilot_state

logger = logging.getLogger(__name__)

# Keys renamed since a live ``config/webapp_config.json`` may have been written
# (the file is gitignored, so a pull never rewrites it): old name -> new name.
# ``claude_config_dir`` held the fleet-config checkout root all along, not
# Claude's own config dir.
_LEGACY_KEYS = {"claude_config_dir": "fleet_config_dir"}
# The state paths whose stored value is dropped when it is the old hooks/state default.
_STATE_PATH_KEYS = {
    "sessions_state_file": "sessions-state.json",
    "chief_plan_file": "chief-plan.json",
    "chief_managed_file": "chief-managed.json",
    "chief_inbox_dir": "chief-inbox",
}


def migrate_legacy_keys(raw: Dict[str, Any], source: Path) -> Dict[str, Any]:
    """``raw`` with each renamed key carried over to its new name, and each
    state path that holds the old ``hooks/state`` default dropped so the
    default (``src/chief/copilot_state.py``) applies.

    In memory only: the next save writes the new name and drops the old one, so
    the live file migrates itself the first time a setting changes. A new key
    already present wins over the old one.
    """
    migrated = dict(raw)
    for key, name in _STATE_PATH_KEYS.items():
        value = migrated.get(key)
        if isinstance(value, str) and copilot_state.is_legacy_default(value, name):
            # A Settings save pins every default; read through, so a migrated machine follows its state.
            del migrated[key]
    for old, new in _LEGACY_KEYS.items():
        if old not in migrated:
            continue
        legacy = migrated.pop(old)
        if new not in migrated:
            migrated[new] = legacy
            logger.info(
                f"ℹ️  {source.name}: key '{old}' is now '{new}'; read it under "
                f"the new name (the file is rewritten on the next save)"
            )
    return migrated
