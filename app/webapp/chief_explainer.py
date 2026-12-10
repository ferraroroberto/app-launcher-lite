"""What Settings > Chief says about the chief's loop.

The plain-words steps and the asks and never lists live here, beside the
doorbell code that enforces part of them; the chief skill
(``copilot/.github/skills/chief/SKILL.md``) holds the rest. The words carry no
number: each live value comes from the setting the runtime reads, and one that
cannot be read is said to be unknown, never replaced by a default.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List

from app.webapp import chief_doorbell
from src.webapp_config import WebappConfig

#: The loop, left to right: ``(id, label, one sentence)``.
STEPS = (
    ("lane-ends", "Lane ends",
     "A lane the chief started finishes a turn, with its report or its question, or exits, "
     "and leaves an event in the chief's mailbox."),
    ("doorbell", "Doorbell",
     "With Doorbell on, the launcher types one fixed line, with no data in it, into the idle "
     "chief to say mail is waiting; the fallback ring is the backup."),
    ("inbox", "Inbox",
     "The chief claims the waiting events; one it never marks done is offered to it again. With "
     "Autopilot on, the launcher closes out a lane that finished clean itself, and does the next "
     "three steps for it."),
    ("verify", "Verify",
     "When a lane says it shipped, the chief checks the merge before it trusts that."),
    ("stop-and-plan", "Stop and plan",
     "On a clean check it marks the issue merged in its plan and stops that lane."),
    ("drain-next", "Drain next",
     "It then starts the next queued plan item, while the worker cap has room."),
)

ASKS = (
    "A decision or a step is yours to make.",
    "A lane needs your own word, or hits the same blocker again after the chief steered it on.",
    "Work would destroy something: you confirm that in the lane's own terminal.",
)

#: The input path does not promise to hold a lane message while a permission
#: prompt is on screen, so that line says so.
NEVER = (
    "Restarts the session-host, which would end every session: it has no command for that.",
    "Approves a permission prompt: it has no command for that, though a message it sends a lane "
    "is not guaranteed to be held while a prompt is on screen.",
    "Touches a session of yours that you did not ask about.",
)

_UNKNOWN = "unknown"


def _on_off(value: bool) -> str:
    return "on" if value else "off"


def right_now(cfg: WebappConfig) -> List[Dict[str, Any]]:
    """The live settings, each with the id of the control that changes it. An
    unreadable settings file leaves ``cfg`` holding defaults, so every value
    is unknown then."""
    readable = not cfg.load_error

    def item(
        key: str, label: str, setting: str,
        read: Callable[[], Any], words: Callable[[Any], str],
    ) -> Dict[str, Any]:
        value = read() if readable else None
        shown = _UNKNOWN if value is None else words(value)
        return {"key": key, "value": value, "text": f"{label} {shown}", "setting": setting}

    # Off disables the percent field, so the switch is what can be focused.
    compact_off = readable and cfg.chief_auto_compact_threshold == 0
    return [
        item("chief_worker_cap", "Worker cap", "chiefWorkerCap",
             lambda: cfg.chief_worker_cap, str),
        item("chief_doorbell", "Doorbell", "chiefDoorbellToggle",
             lambda: chief_doorbell.doorbell_on(cfg), _on_off),
        item("chief_fallback_minutes", "Fallback ring", "chiefFallbackMinutes",
             lambda: chief_doorbell.fallback_minutes(cfg),
             lambda v: f"after {v} min" if v else "off"),
        item("chief_auto_compact_threshold", "Compact",
             "chiefAutoCompactToggle" if compact_off else "chiefAutoCompactThreshold",
             lambda: cfg.chief_auto_compact_threshold,
             lambda v: f"at {v}%" if v else "off"),
    ]


def explainer_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """The loop, the live values and the two lists, as ``GET /api/config`` sends them."""
    return {
        "steps": [{"id": key, "label": label, "text": text} for key, label, text in STEPS],
        "now": right_now(cfg),
        "asks": list(ASKS),
        "never": list(NEVER),
    }
