"""Whether a typed doorbell line reached the chief, and the plain reason when it did not."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.webapp import chief_doorbell as bell_mod
from app.webapp.chief_doorbell import Doorbell, _SkipLog, tick_once
from src.clients import session as session_client
from tests.unit.chief.test_chief_doorbell import _cfg, _Clock, _obs, _run_ticks, _setup

#: What the host answers for every line under its bulk threshold, landed or not.
_UNVERIFIED = {"reason": "unverified", "delivered": True, "submit_state": "unconfirmed"}


class TestLanding:
    """The host cannot confirm a line this short, so the chief's own turn is the proof."""

    async def _ring(self, tmp_path, monkeypatch, after_send):
        monkeypatch.setattr(bell_mod, "LANDING_POLL_SECONDS", 0.01, raising=False)
        monkeypatch.setattr(bell_mod, "LANDING_SECONDS", 0.3, raising=False)
        cfg, _ = _setup(tmp_path, monkeypatch)

        def send(port, sid, data, submit=True):
            after_send(Path(cfg.sessions_state_file))
            return dict(_UNVERIFIED)

        clock, bell, skips = _Clock(), Doorbell(), _SkipLog()
        for clock.t in (0.0, 3.0):
            decision = await tick_once(
                cfg, bell, skips, now=clock, send_fn=send, record_fn=lambda *a, **k: True)
        return decision

    async def test_an_unverified_ring_that_starts_a_turn_rang(self, tmp_path, monkeypatch, caplog):
        def chief_works(state):
            state.write_text(state.read_text("utf-8").replace("needs-you", "working"), "utf-8")

        with caplog.at_level(logging.INFO, logger=bell_mod.logger.name):
            assert await self._ring(tmp_path, monkeypatch, chief_works) == "ring"
        assert "chief doorbell rang, chief started a turn" in caplog.text
        assert "not delivered" not in caplog.text

    @pytest.mark.parametrize("after_send, why", [
        (lambda state: None, "typed, but the chief started no turn"),
        (lambda state: state.with_name("chief-inbox").rename(state.with_name("gone")),
         "typed, but the chief started no turn"),
    ], ids=["still idle", "mail gone but no turn"])
    async def test_a_ring_with_no_turn_after_it_is_not_delivered(
            self, tmp_path, monkeypatch, caplog, after_send, why):
        with caplog.at_level(logging.WARNING, logger=bell_mod.logger.name):
            assert await self._ring(tmp_path, monkeypatch, after_send) == "ring not delivered"
        assert f"host=abc1234/fresh why=[{why}]" in caplog.text

    @pytest.mark.parametrize("before, after, elapsed, started", [
        (dict(), dict(status="working"), 1, True),
        (dict(), dict(status="unknown"), 9, False),
        (dict(), dict(status="working", chief_sid="another"), 9, False),
        # A stuck label proves nothing by itself: only output well past the line's own echo does.
        (dict(status="working"), dict(status="working", output_age=8.0), 9, False),
        (dict(status="working"), dict(status="working", output_age=1.0), 9, True),
        (dict(status="working"), dict(status="working", output_age=None), 9, False),
    ])
    def test_what_counts_as_a_turn(self, before, after, elapsed, started):
        assert bell_mod._turn_started(_obs(**before), _obs(**after), elapsed) is started

    async def test_a_refusing_older_host_is_named_with_its_class_and_build(self, caplog, host_build):
        def refuse():
            raise session_client.SessionHostError("not allowed", status=403)

        host_build["freshness"] = "stale-relevant"
        with caplog.at_level(logging.WARNING, logger=bell_mod.logger.name):
            await _run_ticks(_cfg(), _obs(), ticks=2, send=refuse)
        assert "ring failed: SessionHostError status=403 not allowed" in caplog.text
        assert ("host=abc1234/stale-relevant why=[the session host refused the call; "
                "the session host is older than the webapp: restart it]") in caplog.text
