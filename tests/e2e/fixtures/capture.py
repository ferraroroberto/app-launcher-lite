"""Each design-surface capture test starts on the session list the one before it did.

A test can leave a session running on the disposable session-host, and how
many are left when a later screen is captured varies between runs.
"""

from __future__ import annotations

import os
from typing import Iterator, Set

import pytest
import requests

from tests.e2e._surface import CAPTURE_ENV
from tests.e2e.fixtures.env import AUTOBOOT_STATE, autoboot_enabled


def _session_ids(host_url: str) -> Set[str]:
    res = requests.get(f"{host_url}/sessions", timeout=(5, 30))
    res.raise_for_status()
    return {str(s["session_id"]) for s in res.json()["sessions"]}


def stop_sessions_added_since(host_url: str, before: Set[str]) -> Set[str]:
    """Kill every session not in ``before``; return the ones still listed."""
    for sid in _session_ids(host_url) - before:
        requests.post(
            f"{host_url}/sessions/{sid}/stop", json={"mode": "kill"}, timeout=(5, 30)
        )
    return _session_ids(host_url) - before


@pytest.fixture(autouse=True)
def _capture_session_isolation(request: pytest.FixtureRequest) -> Iterator[None]:
    """In capture mode, stop what the test added to the disposable host.

    A wider-scoped fixture is set up before this one, so its sessions are in
    ``before`` and stay running. Autouse also makes this the last to tear down,
    after the test's own session fixtures.
    """
    if not os.environ.get(CAPTURE_ENV) or not autoboot_enabled(request.config):
        yield
        return
    request.getfixturevalue("base_url")  # boots the disposable servers
    host_url = f"http://127.0.0.1:{AUTOBOOT_STATE['session_host_port']}"
    before = _session_ids(host_url)
    yield
    left = stop_sessions_added_since(host_url, before)
    if left:
        pytest.fail(f"capture: {len(left)} session(s) still listed after stopping them")
