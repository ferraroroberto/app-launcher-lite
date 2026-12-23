"""Auto-drain only asks the dispatch route for a model it accepts, and does nothing at worker cap 0.

The real ``chief_ops.py drain`` runs in a child process (this folder is itself a package named
``chief``, so the Copilot one cannot be imported here) against a loopback launcher whose settings
reply is the app's own chief settings payload and whose start route is the app's own model check.
Only the two ``glab`` reads are faked.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.webapp.routers.board import board_chief, board_spawn
from src.subprocess_flags import NO_WINDOW
from src.webapp_config import WebappConfig

_LIB = Path(__file__).resolve().parents[3] / "copilot" / "skills" / "_lib"
_DRAIN_LAST = "chief-drain-last.json"  # drain.LAST_FILENAME

_BOOT = """
import json, sys
sys.path.insert(0, sys.argv[1])
import chief_ops
from chief import drain, launcher, lite_trust
issues = json.loads(sys.argv[2])
drain.fetch_open_issues = lambda: (issues, [])
launcher.fetch_issue_state = lambda repo, number, **_: {"state": "OPEN", "labels": []}
lite_trust.trust_refusal = lambda *_a, **_k: None  # the made-up repos have no folder to trust
sys.exit(chief_ops.main(sys.argv[3:]))
"""


def _launcher(cfg: WebappConfig, posted: list) -> ThreadingHTTPServer:
    gets = {
        "/api/board": {"columns": {"claude_turn": [], "your_turn": []}, "live_sessions": {"available": True},
                       "stale": False},
        "/api/board/chief/settings": {"settings": board_chief._chief_settings_payload(cfg)},
        "/api/board/chief/skills": {"ready": True, "source": "bundled"},
        "/api/jobs": {"jobs": []},
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            pass

        def _reply(self, status: int, body: dict) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self._reply(200, gets[self.path])

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posted.append(body.get("model"))
            try:
                board_spawn._agent_and_flags(cfg, str(body.get("model") or ""))
            except HTTPException as exc:
                self._reply(exc.status_code, {"detail": exc.detail})
                return
            self._reply(200, {"session": {"session_id": "lane-1"}})

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


@pytest.fixture
def run_drain(tmp_path, monkeypatch):
    """``run(cfg, issues, verb)`` runs one verb and returns (stdout+stderr, posted models, plan or None)."""
    monkeypatch.setattr(board_spawn.agents, "is_installed", lambda _: True)
    plan_path = tmp_path / "chief-plan.json"
    env = {**os.environ, "COPILOT_HOOKS_STATE_DIR": str(tmp_path), "APP_LAUNCHER_SESSION_ID": "chief-sid",
           "PYTHONUTF8": "1"}

    def run(cfg: WebappConfig, issues: tuple = (), verb: str = "drain") -> tuple:
        posted: list = []
        server = _launcher(cfg, posted)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            done = subprocess.run(
                [sys.executable, "-B", "-c", _BOOT, str(_LIB), json.dumps(list(issues)), verb,
                 "--base-url", f"http://127.0.0.1:{server.server_address[1]}", "--plan-file", str(plan_path)],
                capture_output=True, encoding="utf-8", env=env, timeout=60, creationflags=NO_WINDOW,
            )
        finally:
            server.shutdown()
            server.server_close()
        assert done.returncode == 0, done.stdout + done.stderr
        plan = json.loads(plan_path.read_text(encoding="utf-8")) if plan_path.exists() else None
        return done.stdout + done.stderr, posted, plan

    run.plan_path = plan_path
    return run


def _cfg(**fields) -> WebappConfig:
    fields = {"chief_ask_when_lane_free": True, **fields}
    return replace(WebappConfig(), copilot_models=["gpt-a", "gpt-b"], chief_auto_drain=True, **fields)


def _audit(kind: str) -> dict:
    return {"number": 7, "title": f"{kind} findings", "labels": [], "repository": {"name": "demo"},
            "body": f"<!-- audit-managed: kind={kind} -->\n\n- [ ] one finding"}


def test_an_auto_drained_audit_row_dispatches_with_an_accepted_model(run_drain):
    out, posted, plan = run_drain(_cfg(), (_audit("documentation"),))
    assert "DRAIN_DISPATCHED=demo#7 session=lane-1" in out, out
    assert posted == ["default"] == [plan["queue"][0]["model"]] == [plan["lanes"][0]["model"]]
    assert "chief_lane_models names no model for the easy tier" in out


@pytest.mark.parametrize("kind,mapping,expected", [
    ("documentation", {"easy": "gpt-a", "hard": "gpt-b"}, "gpt-a"),
    ("perf-review", {"easy": "gpt-a", "hard": "gpt-b"}, "gpt-b"),
    ("perf-review", {"hard": "gone-model"}, "default"),
])
def test_the_tier_maps_to_an_offered_model_else_default(run_drain, kind, mapping, expected):
    out, posted, plan = run_drain(_cfg(chief_lane_models=mapping), (_audit(kind),))
    assert posted == [expected] == [plan["queue"][0]["model"]], out
    assert ("which is not an offered model" in out) is (expected == "default")


@pytest.mark.parametrize("row_model,expected", [("sonnet", "gpt-a"), ("gpt-b", "gpt-b")])
def test_a_queued_row_drops_a_claude_name_and_keeps_a_copilot_model(run_drain, tmp_path, row_model, expected):
    brief = tmp_path / "brief.md"
    brief.write_text("Fix it.", encoding="utf-8")
    row = {"repo": "demo", "ref": "#7", "title": "queued", "status": "queued",
           "model": row_model, "brief": str(brief)}
    run_drain.plan_path.write_text(json.dumps(
        {"version": 1, "updated_at": "2026-01-01T00:00:00Z", "lanes": [], "queue": [row],
         "waiting_on_owner": []}), encoding="utf-8")
    out, posted, plan = run_drain(_cfg(chief_lane_models={"easy": "gpt-a"}))
    assert posted == [expected] == [plan["queue"][0]["model"]] == [plan["lanes"][0]["model"]], out


def test_cap_zero_drains_nothing(run_drain):
    out, posted, plan = run_drain(_cfg(chief_worker_cap=0), (_audit("documentation"),))
    assert "DRAIN=cap-zero" in out and "SLOTS_IDLE" not in out, out
    assert (posted, plan) == ([], None)


@pytest.mark.parametrize("cap,expected", [(0, "SLOTS_IDLE=0"), (2, "SLOTS_IDLE=2 ")])
def test_a_recorded_idle_line_holds_only_while_the_cap_allows_a_lane(run_drain, tmp_path, cap, expected):
    """The line the last drain recorded may predate a save of cap 0."""
    (tmp_path / _DRAIN_LAST).write_text(
        json.dumps({"at": time.time(), "line": "SLOTS_IDLE=2 reason=no-eligible-rows"}), encoding="utf-8")
    out, _posted, _plan = run_drain(_cfg(chief_worker_cap=cap), verb="slots-idle")
    assert expected in out, out


def test_a_recorded_idle_line_is_ignored_while_ask_when_a_lane_is_free_is_off(run_drain, tmp_path):
    (tmp_path / _DRAIN_LAST).write_text(
        json.dumps({"at": time.time(), "line": "SLOTS_IDLE=2 reason=no-eligible-rows"}), encoding="utf-8")
    out, _posted, _plan = run_drain(_cfg(chief_ask_when_lane_free=False), verb="slots-idle")
    assert "SLOTS_IDLE=off reason=ask-off" in out and "SLOTS_IDLE=2" not in out, out
