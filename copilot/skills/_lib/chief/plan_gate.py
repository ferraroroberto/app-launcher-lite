"""The plan-gate stance every chief dispatch brief carries.

`/issue-start` stops at a plan gate for an enhancement unless the brief waives it. A lane the
chief dispatches builds straight through by default, so the waiver is appended here instead of
depending on the chief typing it; `dispatch --plan-gate` keeps the gate for one lane.
"""

from __future__ import annotations

import re

NO_PLAN_GATE_RULE = (
    "No plan gate: build straight through. `/issue-start`'s plan gate is waived for this run. "
    "Post your plan as a short comment on the issue, then build, gate and ship with `/issue-finish`. "
    "Stop for the owner only when the work needs a big call this brief does not settle: a new repo or "
    "architecture, deleting or migrating data, a security or privacy change, a public write beyond the "
    "normal merge request, or a real product choice. Then state the question and options in your output "
    "and stop."
)

KEEP_PLAN_GATE_RULE = (
    "The plan gate applies to this run, overriding any earlier waiver in this brief. Follow "
    "`/issue-start`'s own rule for the issue's type: a `bug`, `chore` or `documentation` issue builds "
    "straight away, an `enhancement` stops with its plan for the owner's answer."
)

# A brief that already says which way the gate goes keeps its own wording (the drain brief does).
_GATE_STANCE = re.compile(r"\bno plan gate\b|\bplan gate (?:applies|stays)\b|\bplan gate is waived\b", re.IGNORECASE)


def with_plan_gate_stance(brief: str, keep_gate: bool) -> str:
    """`brief` plus its plan-gate stance: the waiver by default, the gate when `keep_gate`.

    A brief that already states a stance is left alone unless `keep_gate` overrides it; the
    standard waiver is removed first so the override never contradicts itself.
    """
    if keep_gate:
        if KEEP_PLAN_GATE_RULE in brief:
            return brief
        return _append(brief.replace(NO_PLAN_GATE_RULE, ""), KEEP_PLAN_GATE_RULE)
    if _GATE_STANCE.search(brief):
        return brief
    return _append(brief, NO_PLAN_GATE_RULE)


def _append(brief: str, paragraph: str) -> str:
    """`brief` then `paragraph` as its own paragraph; a blank brief is just the paragraph."""
    head = brief.strip()
    return (head + "\n\n" if head else "") + paragraph + "\n"
