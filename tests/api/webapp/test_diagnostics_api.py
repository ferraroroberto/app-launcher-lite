"""POST /api/diagnostics and GET /api/diagnostics/{name}: save, download, gate.

Every log line and secret here is invented.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src import diagnostics_bundle
from src.chief.lanes import wake_trail
from src.middleware.routes import terminal_guard_level
from src.monitoring import heal_incidents
from tests._pc_trust import treat_testclient_as_pc


@pytest.fixture
def diag_client(webapp_client, tmp_path, monkeypatch):
    """The webapp, its bundle reading a temp log folder and writing to a temp
    output folder, and the test client treated as the PC itself so the
    passkey gate steps aside (the gate's own row is tested below)."""

    client, app, _ = webapp_client
    logs = tmp_path / "webapp"
    logs.mkdir(exist_ok=True)
    stamp = (datetime.now() - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S,000")
    (logs / "webapp-warnings.log").write_text(
        f"{stamp} [WARNING] probe: Authorization: Bearer leakyleakyleaky\n",
        encoding="utf-8",
    )
    sources = diagnostics_bundle.Sources(
        log_dir=logs, inbox_dir=tmp_path / "inbox", managed_file=tmp_path / "m.json",
        sessions_file=tmp_path / "s.json", webapp_port=1, session_host_port=2,
        tray_pid_file=tmp_path / ".tray.pid",
    )
    out = tmp_path / "out"
    monkeypatch.setattr(diagnostics_bundle, "sources_from_config", lambda cfg: sources)
    monkeypatch.setattr(diagnostics_bundle, "process_lines", lambda *a: [])
    monkeypatch.setattr(diagnostics_bundle, "OUTPUT_DIR", out)
    treat_testclient_as_pc(monkeypatch)
    return client, out


def test_save_then_download_returns_the_redacted_file(diag_client):
    client, out = diag_client
    res = client.post("/api/diagnostics", json={"minutes": 15})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["path"].startswith(str(out))
    assert body["bytes"] > 0
    got = client.get(f"/api/diagnostics/{body['name']}")
    assert got.status_code == 200
    assert got.text.startswith("App Launcher Lite diagnostics")
    assert "probe: Authorization: [REDACTED]" in got.text
    assert "leakyleakyleaky" not in got.text


def test_heal_incidents_are_listed_newest_first_and_redacted(diag_client, tmp_path, monkeypatch):
    client, _ = diag_client
    monkeypatch.setattr(heal_incidents, "INCIDENTS_FILE", tmp_path / "heal-incidents.json")
    assert client.get("/api/heal-incidents").json() == {"incidents": []}
    for n in range(heal_incidents.MAX_INCIDENTS + 1):
        heal_incidents.add({"at": f"2026-03-0{n + 1}T10:00:00+00:00", "saw": "down for 5 min", "trigger": "restart failed",
                            "error": "OSError: token=leakyleaky", "outcome": "Came back in 4s",
                            "cause": "Port refused: process alive, not listening",
                            "evidence": {"before the restart": {"log": ["a log line"]}}})
    rows = client.get("/api/heal-incidents").json()["incidents"]
    assert [r["at"][:10] for r in rows] == [f"2026-03-0{n}" for n in (5, 4, 3, 2)]
    assert rows[0]["reason"] == "down for 5 min · first restart failed: OSError: token=[REDACTED]"
    assert rows[0]["outcome"] == "Came back in 4s"
    assert rows[0]["cause"] == "Port refused: process alive, not listening"
    assert "a log line" not in str(rows)
    saved = client.get(f"/api/diagnostics/{client.post('/api/diagnostics', json={'minutes': 15}).json()['name']}").text
    assert {"    webapp output: last 1 lines", "      a log line"} <= set(saved.splitlines())


def test_only_the_offered_windows_and_saved_names_are_accepted(diag_client):
    client, _ = diag_client
    assert client.post("/api/diagnostics", json={"minutes": 7}).status_code == 400
    assert client.get("/api/diagnostics/diagnostics-20990101-000000.txt").status_code == 404
    assert client.get("/api/diagnostics/..%2Fconfig.json").status_code == 404


def test_request_stats_reports_the_table_and_the_cache_age_without_scanning(diag_client):
    client, _ = diag_client
    app = client.app
    app.state.webapp_config.request_budgets = {"board": [2.0, 4.0]}
    res = client.get("/api/request-stats", params={"window_s": 60})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["budgets"]["board"] == {"soft_s": 2.0, "hard_s": 4.0}
    assert body["budgets"]["send"] == {"soft_s": 5.0, "hard_s": 10.0}
    assert body["window_s"] == 60
    assert body["max_inflight"] >= 1  # this very request
    assert body["git_status_age_s"] is None  # no scan has run, and asking started none
    assert getattr(app.state, "git_status_cache", None) in (None, {})
    for name in ("hot-poll", "session-reads", "input", "git-status"):
        assert set(body["pools"][name]) == {"limit", "ceiling", "running", "waiting"}
    assert client.get("/api/request-stats", params={"window_s": 0}).status_code == 422


def test_both_routes_are_passkey_gated():
    assert terminal_guard_level("/api/diagnostics") == "passkey"
    assert terminal_guard_level("/api/diagnostics/diagnostics-20990101-000000.txt") == "passkey"


def test_the_lane_wake_trail_reads_the_configured_chief_files(diag_client, tmp_path, monkeypatch):
    client, _ = diag_client
    monkeypatch.setattr(wake_trail, "LOG_DIR", tmp_path / "webapp")
    state = tmp_path / "chief"
    (state / "chief-inbox").mkdir(parents=True)
    stamp = (datetime.now() - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S,000")
    (state / "chief-decisions.log").write_text(
        f"{stamp} [INFO] mailbox: turn-end for lane-one: skipped, within 45s of the last (9s)\n", encoding="utf-8")
    cfg = client.app.state.webapp_config
    cfg.chief_inbox_dir, cfg.chief_managed_file = str(state / "chief-inbox"), str(state / "chief-managed.json")
    res = client.get("/api/lane-wake-trail")
    assert res.status_code == 200, res.text
    assert [(lane["lane"], lane["cause"]) for lane in res.json()["lanes"]] == [("lane-one", "A")]
    assert res.json()["minutes"] == 60
    assert client.get("/api/lane-wake-trail", params={"minutes": 15}).json()["minutes"] == 15
    assert client.get("/api/lane-wake-trail", params={"minutes": 45}).status_code == 400
