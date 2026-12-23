"""A test run's usage events are not stored: the log counts real use only.

``scripts/run-e2e.ps1`` drives the live tray, so a disposable data folder
cannot keep its clicks out; the automated browser declares itself instead
(``static/shell/usage.js``) and the server drops what it sends.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e._autoboot_env import runtime_data_env

_BATCH = {
    "session_id": "0" * 32, "device_class": "desktop", "os_class": "windows",
    "events": [{"kind": "tap", "id": "settings-open"}],
}


def test_a_test_runs_batch_adds_no_row_and_a_visit_still_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
) -> None:
    for name, value in runtime_data_env(tmp_path / "data").items():
        monkeypatch.setenv(name, value)
    client = request.getfixturevalue("webapp_client")[0]  # built after the env, like a boot

    def rows() -> int:
        return client.get("/api/usage/summary?days=1").json()["events"]

    client.post("/api/usage/events", json=_BATCH, headers={"X-Launcher-Origin": "test"})
    assert rows() == 0

    visit = client.post("/api/usage/events", json=_BATCH)
    assert visit.json() == {"accepted": 1, "rejected": 0}
    assert rows() == 1
