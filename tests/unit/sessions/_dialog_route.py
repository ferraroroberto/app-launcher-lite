"""The terminal a dialog route types into, for the plan and permission route tests.

A route re-checks the event log and the screen before it types: this stands in
for both, so a test sets what the log holds and what the terminal shows, and
reads back the keys the route typed.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


class Screen:
    """A terminal whose dialog follows the keys typed into it."""

    def __init__(self, lines: List[str]) -> None:
        self.lines = lines
        self.typed: List[Any] = []
        self.log_closes = True


def wire(monkeypatch, router, log, lines: List[str]) -> Tuple[Screen, Dict[str, Any]]:
    """Point ``router`` at ``log`` and a terminal showing ``lines``; ``state["session"] = None`` ends the session."""
    term = Screen(lines)
    state: Dict[str, Any] = {"session": {"session_id": "s1", "kind": "pty", "rows": 40, "cols": 120}}

    async def source(sid, cfg):
        if state["session"] is None:
            return "session_not_found", None, None, "", "", None
        return None, "copilot", log, "copilot", "", state["session"]

    async def screen(cfg, session):
        return term.lines

    monkeypatch.setattr(router, "resolve_source", source)
    monkeypatch.setattr(router, "_copilot_screen", screen)
    return term, state
