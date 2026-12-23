"""The launcher's fallback wake: a fake clock drives it minute by minute,
fake reads and a fake send stand in for the session-host, so nothing types
into a real session."""

from __future__ import annotations

import logging
import os
from types import SimpleNamespace

import pytest

from app.webapp import chief_doorbell as bell_mod
from app.webapp.chief_doorbell import Observation, _SkipLog, fallback_tick_once
from src.board.owner import owner_checks
from src.chief.lanes import fallback_wake, startable
from src.chief.lanes.fallback_wake import Facts, FallbackWake, RowCheck

_CONFIRMED = {"reason": "ok", "delivered": True, "submit_state": "confirmed"}
_MIN = 60.0


def _facts(**kw) -> Facts:
    base = dict(oldest_age=None, free_slots=0, queued=0, idle=True, dirty=False)
    base.update(kw)
    return Facts(**base)


async def _can_start(_cfg, _sid):
    return RowCheck(True, "ref=app#1")


async def _run(minutes, facts_at, *, steps, rows_fn=_can_start, **cfg_fields):
    """Check once a minute for ``steps`` minutes; ``facts_at(t)`` gives the
    facts at clock ``t``. ``rows_fn=None`` leaves the real startable check in.
    Returns (decisions, sends)."""
    cfg = SimpleNamespace(chief_fallback_minutes=minutes, session_host_port=54321, **cfg_fields)
    rows = {} if rows_fn is None else {"rows_fn": rows_fn}
    clock = SimpleNamespace(t=0.0)
    sends, decisions, observes = [], [], []

    async def fake_observe(_cfg):
        observes.append(clock.t)
        obs = Observation(pending=1, chief_sid="chief-sid", status="idle-finished", dirty=False)
        return obs, facts_at(clock.t)

    def fake_send(port, sid, data, submit=True):
        sends.append((clock.t, sid, data))
        return dict(_CONFIRMED)

    fallback, skips = FallbackWake(), _SkipLog()
    for _ in range(steps):
        decisions.append(await fallback_tick_once(
            cfg, fallback, skips, now=lambda: clock.t, observe_fn=fake_observe,
            send_fn=fake_send, record_fn=lambda *a, **k: True, **rows,
        ))
        clock.t += _MIN
    return decisions, sends, observes


class TestFallbackTick:
    async def test_a_missed_mailbox_event_rings_after_n_minutes_and_logs_why(self, caplog):
        """Acceptance: the doorbell never delivered (event waits from t=0);
        the fallback rings at 30 minutes, once, and the log names the reason."""
        with caplog.at_level(logging.INFO, logger=bell_mod.logger.name):
            decisions, sends, _ = await _run(30, lambda t: _facts(oldest_age=t), steps=61)
        assert [t for t, _, _ in sends] == [30 * _MIN, 60 * _MIN]
        assert decisions[30] == "ring" and decisions[29] == "nothing waiting"
        assert sends[0][2] == bell_mod.DOORBELL_LINE
        rings = [r.getMessage() for r in caplog.records if "chief fallback rang" in r.getMessage()]
        assert len(rings) == 2 and "fallback=mailbox (oldest event waited 30 min)" in rings[0]

    async def test_free_slots_beside_queued_rows_ring_once_per_window(self):
        """Acceptance: idle slots held for N minutes give one ring, and no
        second ring inside the next window."""
        decisions, sends, _ = await _run(10, lambda t: _facts(free_slots=2, queued=3), steps=15)
        assert [t for t, _, _ in sends] == [10 * _MIN]
        assert decisions[10] == "ring" and decisions[11] == "nothing waiting"

    async def test_zero_is_off_and_reads_nothing(self):
        """Acceptance: 0 turns it off; no read, no ring, however late the mail."""
        decisions, sends, observes = await _run(0, lambda t: _facts(oldest_age=9e9), steps=90)
        assert decisions == ["off"] * 90 and sends == [] and observes == []

    async def test_slots_with_no_queued_rows_never_ring(self):
        decisions, sends, _ = await _run(5, lambda t: _facts(free_slots=3, queued=0), steps=20)
        assert sends == [] and set(decisions) == {"nothing waiting"}


class TestLaneIdle:
    """A chief-managed lane idle at a turn end rings the chief once per park."""

    @staticmethod
    def _lane(t, sid="lane-1", since=0.0):
        return (fallback_wake.IdleLane(sid, max(t - since, 0.0)),)

    async def test_a_lane_idle_for_the_window_rings_once_and_names_the_reason(self, caplog):
        with caplog.at_level(logging.INFO, logger=bell_mod.logger.name):
            decisions, sends, _ = await _run(
                30, lambda t: _facts(idle_lanes=self._lane(t)), steps=100
            )
        assert [t for t, _, _ in sends] == [30 * _MIN]
        assert decisions[29] == "nothing waiting" and decisions[30] == "ring"
        assert decisions[31] == "nothing waiting"
        rang = next(r.getMessage() for r in caplog.records if "chief fallback rang" in r.getMessage())
        assert "fallback=lane-idle (1 lane(s) idle at a turn end, longest 30 min)" in rang

    async def test_a_lane_that_works_again_and_parks_again_rings_again(self):
        def facts(t):
            if 40 * _MIN <= t < 50 * _MIN:
                return _facts(idle_lanes=())
            since = 0.0 if t < 40 * _MIN else 50 * _MIN
            return _facts(idle_lanes=self._lane(t, since=since))

        _, sends, _ = await _run(30, facts, steps=100)
        assert [t for t, _, _ in sends] == [30 * _MIN, 80 * _MIN]

    async def test_an_unreadable_lane_list_never_rings_and_keeps_the_rung_lane_quiet(self):
        def facts(t):
            return _facts(idle_lanes=None if 31 * _MIN <= t < 40 * _MIN else self._lane(t))

        decisions, sends, _ = await _run(30, facts, steps=60)
        assert [t for t, _, _ in sends] == [30 * _MIN]
        assert decisions[35] == "nothing waiting"

    async def test_a_lane_idle_less_than_the_window_never_rings(self):
        _, sends, _ = await _run(30, lambda t: _facts(idle_lanes=self._lane(t, since=t - 29 * _MIN)), steps=60)
        assert sends == []

    async def test_a_busy_chief_holds_the_ring_and_the_lane_is_not_marked_as_rung(self):
        decisions, sends, _ = await _run(
            10, lambda t: _facts(idle_lanes=self._lane(t), idle=t >= 20 * _MIN), steps=25
        )
        assert [t for t, _, _ in sends] == [20 * _MIN]
        assert decisions[10] == "chief not idle"


class TestIdleLanes:
    """The launcher glue: which lanes count as idle at a turn end, and for how long."""

    def _cfg(self, tmp_path):
        return SimpleNamespace(sessions_state_file=str(tmp_path / "state.json"), chief_inbox_dir=str(tmp_path))

    def _run(self, monkeypatch, tmp_path, cards, live, managed=frozenset({"lane", "busy", "gone", "silent", "other"})):
        monkeypatch.setattr(bell_mod.board, "read_sessions_state", lambda path: {"rows": []})
        monkeypatch.setattr(bell_mod.board, "merge_sessions", lambda live_, rows: cards)
        return bell_mod.idle_lanes(self._cfg(tmp_path), live, "chief", managed, now=10_000.0)

    def test_only_idle_finished_managed_live_lanes_with_a_known_silence_count(self, monkeypatch, tmp_path):
        cards = [
            {"session_id": "chief", "status": "idle-finished"},
            {"session_id": "lane", "status": "idle-finished"},
            {"session_id": "busy", "status": "working"},
            {"session_id": "gone", "status": "idle-finished"},
            {"session_id": "silent", "status": "idle-finished"},
            {"session_id": "other", "status": "idle-finished"},
            {"session_id": "unmanaged", "status": "idle-finished"},
        ]
        live = [
            {"session_id": "chief", "alive": True, "last_output_at": 1.0},
            {"session_id": "lane", "alive": True, "last_output_at": 10_000.0 - 2400},
            {"session_id": "busy", "alive": True, "last_output_at": 1.0},
            {"session_id": "gone", "alive": False, "last_output_at": 1.0},
            {"session_id": "silent", "alive": True},
            {"session_id": "unmanaged", "alive": True, "last_output_at": 1.0},
        ]
        lanes = self._run(monkeypatch, tmp_path, cards, live, managed={"lane", "busy", "gone", "silent"})
        assert lanes == (fallback_wake.IdleLane("lane", 2400.0),)

    def test_a_newer_turn_end_than_the_silence_shortens_the_age(self, monkeypatch, tmp_path):
        stamp = tmp_path / ".turn-end-lane.stamp"
        stamp.write_text("", encoding="utf-8")
        os.utime(stamp, (10_000.0 - 300, 10_000.0 - 300))
        cards = [{"session_id": "lane", "status": "idle-finished"}]
        live = [{"session_id": "lane", "alive": True, "last_output_at": 10_000.0 - 2400}]
        assert self._run(monkeypatch, tmp_path, cards, live) == (fallback_wake.IdleLane("lane", 300.0),)

    def test_an_unreadable_registry_is_unknown_not_empty(self, monkeypatch, tmp_path):
        assert self._run(monkeypatch, tmp_path, [], [], managed=None) is None


def _copilot_folder(tmp_path, monkeypatch, line):
    """A Copilot folder whose ``chief_ops.py`` prints ``line``, run as a real child."""
    script = tmp_path / "skills" / "_lib" / "chief_ops.py"
    script.parent.mkdir(parents=True)
    script.write_text(f"print({line!r})", encoding="utf-8")
    for name in ("cli_env", "_cli_env"):
        monkeypatch.setattr(owner_checks, name, lambda: dict(os.environ), raising=False)
    return {"fleet_config_dir": str(tmp_path), "chief_plan_file": str(tmp_path / "plan.json")}


class TestStartableRows:
    """The slots trigger rings only when a queued row can start, asked through
    the real child-process check."""

    async def test_only_held_rows_never_ring_and_the_log_names_the_skip(self, tmp_path, monkeypatch, caplog):
        """Regression: held rows beside a free slot rang the chief every window."""
        cfg = _copilot_folder(tmp_path, monkeypatch, "STARTABLE=no reason=rows-held queued=4")
        with caplog.at_level(logging.INFO, logger=bell_mod.logger.name):
            decisions, sends, observes = await _run(
                10, lambda t: _facts(free_slots=1, queued=4), steps=35, rows_fn=None, **cfg
            )
        assert sends == []
        held = "no startable row (rows-held queued=4)"
        assert set(decisions[10:]) == {held}
        assert any(f"fallback skip: {held}" in r.getMessage() for r in caplog.records)
        # One look per window (minutes 10, 20, 30), each re-reading the chief after it.
        assert len(observes) == 35 + 3

    @pytest.mark.parametrize("line, why", [
        ("STARTABLE=yes ref=app#1", ""),
        ("STARTABLE=unknown reason=state-unreadable", "startable rows unknown (state-unreadable)"),
        ("usage: chief_ops: invalid choice", "startable rows unknown (no STARTABLE line)"),
    ])
    async def test_a_startable_or_unknown_row_rings_as_before(self, tmp_path, monkeypatch, caplog, line, why):
        cfg = _copilot_folder(tmp_path, monkeypatch, line)
        with caplog.at_level(logging.INFO, logger=bell_mod.logger.name):
            decisions, sends, _ = await _run(
                10, lambda t: _facts(free_slots=2, queued=3), steps=15, rows_fn=None, **cfg
            )
        assert [t for t, _, _ in sends] == [10 * _MIN] and decisions[10] == "ring"
        rang = next(r.getMessage() for r in caplog.records if "chief fallback rang" in r.getMessage())
        assert "fallback=slots (2 free, 3 queued for 10 min)" in rang and why in rang

    async def test_a_mailbox_ring_never_asks_about_rows(self):
        async def never(_cfg, _sid):
            raise AssertionError("a mailbox ring asked about rows")

        _, sends, _ = await _run(
            10, lambda t: _facts(oldest_age=t, free_slots=1, queued=4), steps=11, rows_fn=never
        )
        assert [t for t, _, _ in sends] == [10 * _MIN]

    def test_a_check_that_cannot_run_is_unknown(self, tmp_path):
        assert startable.check_rows(str(tmp_path), "plan.json", "sid").startable is None


class TestDecideSafety:
    def test_never_rings_a_busy_chief_or_over_a_dirty_composer(self):
        fb = FallbackWake()
        assert fb.decide(5, _facts(oldest_age=600, idle=False), 0).reason == "chief not idle"
        assert fb.decide(5, _facts(oldest_age=600, dirty=True), 60).reason == "composer dirty"
        assert fb.decide(5, _facts(oldest_age=600, blocked="no live chief"), 120).reason == "no live chief"

    def test_an_unknown_composer_rings_once_after_the_window(self):
        """An unknown input line would hold the bell forever: past N minutes
        the ring goes through once, and the next waits a whole window."""
        fb = FallbackWake()
        facts = _facts(oldest_age=3600, dirty=None)
        held = [fb.decide(5, facts, t * _MIN).ring for t in range(5)]
        assert held == [False] * 5
        ring = fb.decide(5, facts, 5 * _MIN)
        assert ring.ring and "composer unknown past the window" in ring.reason
        assert not any(fb.decide(5, facts, t * _MIN).ring for t in range(6, 10))

    def test_a_dirty_composer_restarts_the_unknown_clock(self):
        fb = FallbackWake()
        fb.decide(5, _facts(oldest_age=3600, dirty=None), 0)
        fb.decide(5, _facts(oldest_age=3600, dirty=True), 4 * _MIN)
        assert not fb.decide(5, _facts(oldest_age=3600, dirty=None), 6 * _MIN).ring


class TestSlotCount:
    _LIVE = [
        {"session_id": "chief-sid", "alive": True, "label": "chief"},
        {"session_id": "lane-1", "alive": True},
        {"session_id": "mine", "alive": True},
        {"session_id": "dead", "alive": False},
        {"session_id": "tg", "alive": True, "label": "telegram:main"},
    ]

    @pytest.mark.parametrize("scope, managed, free", [
        ("chief", {"lane-1"}, 2), ("all", None, 1), ("chief", None, None),
    ])
    def test_counts_workers_by_scope(self, scope, managed, free):
        assert fallback_wake.free_slots(self._LIVE, "chief-sid", 3, scope, managed) == free

    @pytest.mark.parametrize("scope,managed", [("all", None), ("chief", set()), ("chief", None)])
    def test_cap_zero_never_has_an_idle_slot(self, scope, managed):
        free = fallback_wake.free_slots(self._LIVE, "chief-sid", 0, scope, managed)
        assert not _facts(free_slots=free, queued=2).slots_idle

    def test_queued_rows_counts_only_queued_and_unreadable_is_unknown(self):
        plan = {"state": "ok", "queue": [{"status": "queued"}, {"status": "building"}, {"status": "queued"}]}
        assert fallback_wake.queued_rows(plan) == 2
        assert fallback_wake.queued_rows({"state": "unreadable"}) is None
