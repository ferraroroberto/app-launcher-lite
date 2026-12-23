"""Remove a chief question from the Board with no chief turn, and put it back on Undo.

The plan file is written only through the Copilot folder's writer: here its
``skills/_lib/chief_plan_dismiss.py``, which edits the plan through ``chief_plan.py``,
keeps the dismissed row for Undo, journals ``dismissed`` and stops the chief asking the
same question again. This module loads that contract by path (the load
:mod:`src.chief.planning.plan_prune` uses) and never opens the plan itself. Nothing is typed into
the chief's terminal: that is the point of the action.

A missing or older writer is its own outcome, :class:`PlanDismissUnavailable`; a plan
written since the Board read it is :class:`PlanDismissStale`, never a removal.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import ModuleType
from typing import Any, Dict

from src._fleet_contract import load_fleet_contract
from src._log_once import log_once

logger = logging.getLogger(__name__)

# The writer module in the Copilot folder's ``skills/_lib``.
_WRITER = "chief_plan_dismiss"

# One warning per distinct failure per process: a writer that is absent stays absent.
_logged_failures: set[str] = set()
_FAILURE_LOG_CAP = 64


class PlanDismissUnavailable(Exception):
    """The Copilot folder cannot serve the removal; the plan file was not touched."""


class PlanDismissStale(Exception):
    """The plan changed since the Board showed it; nothing was removed."""


class PlanDismissMissing(Exception):
    """No such question (to remove), or no such removed question (to restore)."""


class PlanDismissRefused(Exception):
    """The writer refused (e.g. a plan it cannot parse); its message is the reason."""


def _load(fleet_config_dir: str) -> ModuleType:
    if not str(fleet_config_dir or "").strip():
        raise PlanDismissUnavailable("The Copilot folder is not set in Settings.")
    path = Path(fleet_config_dir) / "skills" / "_lib" / f"{_WRITER}.py"
    if not path.is_file():
        raise PlanDismissUnavailable(
            "The chief plan writer in the Copilot folder is too old to remove a question; update it."
        )
    try:
        module = load_fleet_contract(str(path.resolve()), "launcher_chief_plan_dismiss", "chief-plan-dismiss")
        for name in ("dismiss_question_file", "restore_question_file", "StalePlan"):
            if getattr(module, name, None) is None:
                raise AttributeError(name)
    except Exception as exc:  # a broken checkout must not become a 500
        log_once(
            _logged_failures, str(exc), _FAILURE_LOG_CAP, logger.warning,
            "⚠️ chief plan: cannot load %s: %s", path, exc,
        )
        raise PlanDismissUnavailable(
            "The chief plan writer in the Copilot folder could not be loaded; update it."
        ) from exc
    return module


def _missing(module: ModuleType) -> type:
    return getattr(getattr(module, "chief_plan", None), "NothingWaiting", LookupError)


def dismiss(fleet_config_dir: str, plan_file: str, item_id: str, updated_at: str) -> Dict[str, Any]:
    """Remove the waiting question ``item_id`` from plan version ``updated_at``; its row. Blocking."""
    module = _load(fleet_config_dir)
    try:
        row = module.dismiss_question_file(Path(plan_file), item_id, updated_at)
    except module.StalePlan as exc:
        logger.info("ℹ️ chief plan: question %s not removed, the plan changed since %s", item_id, updated_at)
        raise PlanDismissStale(str(exc)) from exc
    except _missing(module) as exc:
        logger.info("ℹ️ chief plan: question %s not removed, it is not waiting", item_id)
        raise PlanDismissMissing(str(exc)) from exc
    except (ValueError, OSError) as exc:
        logger.warning("⚠️ chief plan: question %s not removed: %s", item_id, exc)
        raise PlanDismissRefused(str(exc)) from exc
    logger.info("ℹ️ chief plan: removed question %s on the Board, no chief turn", item_id)
    return row


def restore(fleet_config_dir: str, plan_file: str, item_id: str) -> Dict[str, Any]:
    """Undo a removal: put question ``item_id`` back in the plan; its row. Blocking."""
    module = _load(fleet_config_dir)
    try:
        row = module.restore_question_file(Path(plan_file), item_id)
    except _missing(module) as exc:
        logger.info("ℹ️ chief plan: question %s not restored, no removal to undo", item_id)
        raise PlanDismissMissing(str(exc)) from exc
    except (ValueError, OSError) as exc:
        logger.warning("⚠️ chief plan: question %s not restored: %s", item_id, exc)
        raise PlanDismissRefused(str(exc)) from exc
    logger.info("ℹ️ chief plan: restored question %s on the Board (Undo)", row.get("id") or item_id)
    return row
