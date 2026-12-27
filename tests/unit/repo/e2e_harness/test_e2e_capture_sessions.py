"""A design-surface capture sees the same session list whatever ran before it."""

from __future__ import annotations

from tests.e2e._capture_session_host import drop_exited_on_list
from tests.e2e.fixtures import capture


class _Manager:
    def __init__(self) -> None:
        self.sessions = {"live": True, "exited": False}

    def list(self) -> list:
        return sorted(self.sessions)

    def reap_dead(self) -> None:
        self.sessions = {sid: alive for sid, alive in self.sessions.items() if alive}


def test_an_exited_session_is_gone_from_the_next_listing():
    manager = _Manager()
    drop_exited_on_list(manager)
    assert manager.list() == ["live"]


def test_only_sessions_added_since_the_baseline_are_stopped(monkeypatch):
    listed = {"held-by-a-wider-fixture", "left-by-the-test"}
    stopped: list = []

    def _stop(url: str, **_kwargs: object) -> None:
        sid = url.split("/")[-2]
        stopped.append(sid)
        listed.discard(sid)

    monkeypatch.setattr(capture, "_session_ids", lambda _url: set(listed))
    monkeypatch.setattr(capture.requests, "post", _stop)
    assert capture.stop_sessions_added_since("http://host", {"held-by-a-wider-fixture"}) == set()
    assert stopped == ["left-by-the-test"]
