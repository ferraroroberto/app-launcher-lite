"""Fixtures the team-os route tests share."""

from __future__ import annotations

import pytest


@pytest.fixture
def captured(monkeypatch):
    from app.webapp.routers.settings import team_os as team_os_router

    seen: dict = {}

    def fake_spawn(project_dir, name, flags, port, kind, agent, rows=40, cols=120, history_lines=None):
        seen.update(project_dir=str(project_dir), name=name, flags=flags, kind=kind)
        return {"session_id": "s1", "kind": kind}

    monkeypatch.setattr(team_os_router, "spawn_claude_session", fake_spawn)
    return seen
