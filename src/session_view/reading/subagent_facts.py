"""What one sub-agent's own log lines say about how it ran.

Measured on Copilot CLI 1.0.129: a sub-agent's events name its model
(``subagent.started``, ``subagent.configured``, ``session.model_change``) and
reasoning effort, each of its model calls writes a ``session.usage_record``
like the main agent's, and ``subagent.completed`` totals its tool calls,
tokens and duration, though not on every run. A figure the log does not carry
has no key here, so the view leaves it out instead of showing a zero.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from src.session_view.conversation.copilot_session import (
    call_usage,
    credits_of,
    window_percent,
)
from src.transcript_flavors._shared import Line

_USAGE = "session.usage_record"
_COMPACTION = "session.compaction_complete"
_MODEL_FIELD = {
    "subagent.started": "model", "subagent.configured": "model",
    "session.model_change": "newModel", "subagent.completed": "model",
}
_ENDS = frozenset({"subagent.completed", "subagent.failed"})
#: Totals an end line may carry: its field, then the name served.
_TOTALS = (("totalToolCalls", "tool_calls"), ("totalTokens", "tokens"), ("durationMs", "duration_ms"))
# A short sub-agent run costs hundredths of a credit; two digits would round it to 0.
_CREDIT_DIGITS = 4
_MARKERS = tuple(f'"{kind}"' for kind in (_USAGE, _COMPACTION, *_MODEL_FIELD, "subagent.failed"))


def _count(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def agent_facts(lines: List[Line], *, partial: bool = False) -> Dict[str, Any]:
    """``model``, ``effort``, ``context_percent``, ``ai_credits``,
    ``tool_calls``, ``tokens`` and ``duration_ms``, each only when ``lines``
    (the agent's own) carry it. ``partial`` lines stop before the agent did,
    so their context use and credits would be wrong and are left out."""
    facts: Dict[str, Any] = {}
    nano = percent = None
    for _offset, raw in lines:
        if not any(marker in raw for marker in _MARKERS):
            continue
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        data = event.get("data") if isinstance(event, dict) else None
        if not isinstance(data, dict):
            continue
        kind = str(event.get("type"))
        model = data.get(_MODEL_FIELD.get(kind, ""))
        if isinstance(model, str) and model.strip():
            facts["model"] = model.strip()
        effort = data.get("reasoningEffort") if kind in _MODEL_FIELD else None
        if isinstance(effort, str) and effort.strip():
            facts["effort"] = effort.strip()
        if kind in _ENDS:
            facts.update({name: data[key] for key, name in _TOTALS if _count(data.get(key))})
        elif kind == _COMPACTION and data.get("success") is not False:
            percent = None
        elif kind == _USAGE and isinstance(data.get("usage"), dict):
            call = call_usage(data["usage"])
            if call.nano_aiu is not None:
                nano = (nano or 0) + call.nano_aiu
            if call.prompt is not None and call.limit:
                percent = window_percent(call.prompt, call.limit)
    if not partial:
        if percent is not None:
            facts["context_percent"] = percent
        if nano is not None:
            facts["ai_credits"] = credits_of(nano, _CREDIT_DIGITS)
    return facts
