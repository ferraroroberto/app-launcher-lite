"""The lane wake trail: what each log says about a lane, and ``unknown`` where one cannot be read.

The A and B sequences driven through the real hook are in ``copilot/tests/test_parked_lane_repro.py``.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.webapp import observability
from src.chief.lanes import wake_trail

NOW = datetime(2026, 3, 4, 12, 0, 0)
SID = "a1b2c3d4e5f6"


class Pc:
    """A chief state folder and a webapp log folder, written line by line."""

    def __init__(self, root: Path) -> None:
        self.inbox = root / "state" / "chief-inbox"
        self.registry = root / "state" / "chief-managed.json"
        self.logs = root / "webapp"
        self.inbox.mkdir(parents=True)
        self.logs.mkdir()
        self.decisions = root / "state" / wake_trail.DECISIONS_LOG_NAME
        self.events = self.logs / wake_trail.EVENTS_LOG_NAME
        self.doorbell = self.logs / wake_trail.DOORBELL_LOG_NAME
        for path in (self.decisions, self.events, self.doorbell):
            path.write_text("", encoding="utf-8")

    def log(self, path: Path, minutes_ago: float, text: str) -> None:
        at = NOW - timedelta(minutes=minutes_ago)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{at:%Y-%m-%d %H:%M:%S},000 [INFO] {text}\n")

    def written(self, minutes_ago: float, event: str, sid: str = SID, kind: str = "turn-end") -> None:
        self.log(self.decisions, minutes_ago,
                 f"mailbox: event written 1-{event}.json kind={kind} lane={sid} issue=demo#12")

    def handled(self, minutes_ago: float, event: str) -> None:
        self.log(self.decisions, minutes_ago, f"mailbox: claimed 1 [{event}] reoffered 0 [] dropped 0")
        self.log(self.decisions, minutes_ago, f"mailbox: acked 1 [{event}] missing 0 []")

    def stamp(self, minutes_ago: float, kind: str = "turn-end") -> None:
        path = self.inbox / f".{kind}-{SID}.stamp"
        path.write_text("", encoding="utf-8")
        at = (NOW - timedelta(minutes=minutes_ago)).timestamp()
        os.utime(path, (at, at))

    def trail(self, minutes: int = 180) -> dict:
        return wake_trail.build(
            inbox=self.inbox, registry=self.registry, log_dir=self.logs, minutes=minutes, now=NOW)

    def lane(self) -> dict:
        lanes = self.trail()["lanes"]
        assert len(lanes) == 1, lanes
        return lanes[0]


@pytest.fixture
def pc(tmp_path: Path) -> Pc:
    return Pc(tmp_path)


def test_the_log_names_are_the_ones_the_webapp_writes() -> None:
    assert observability._DOORBELL_LOG_PATH == wake_trail.LOG_DIR / wake_trail.DOORBELL_LOG_NAME
    assert observability._CHIEF_EVENTS_LOG_PATH == wake_trail.LOG_DIR / wake_trail.EVENTS_LOG_NAME


def test_a_published_turn_end_shows_its_ring_its_chief_turn_and_the_wait(pc: Pc) -> None:
    pc.written(61, "e1")
    pc.log(pc.doorbell, 60.5, "🔔 chief doorbell rang, submit confirmed (idle=True) reason=None")
    pc.handled(60, "e1")
    lane = pc.lane()
    assert (lane["cause"], lane["why"]) == ("B", "published and handled, then quiet 1h 1m")
    assert lane["idle_s"] == 61 * 60
    assert (lane["turns"][0]["ring"], lane["turns"][0]["chief"]) == ("rang", "handled")


_LOST = "⚠️ chief doorbell ring not delivered: submit_state=unconfirmed delivered=True reason=unverified"


@pytest.mark.parametrize("line, ring, why", [
    ("⚠️ chief doorbell ring failed: SessionHostError status=403 no (idle=True) host=abc/stale-relevant "
     "why=[the session host refused the call]", "failed", "the session host refused the call"),
    (f"{_LOST} (idle=True)", "failed", "typed, but the session host could not confirm it"),
    # Stamped 6 s after the chief claimed the mail, but typed 12 s before that.
    ("🔔 chief doorbell rang, chief started a turn after=18s (idle=True) reason=unverified", "rang", None),
])
def test_a_ring_says_why_it_failed_and_counts_from_when_it_was_typed(pc: Pc, line, ring, why) -> None:
    pc.written(61, "e1")
    pc.handled(60, "e1")
    pc.log(pc.doorbell, 59.9 if ring == "rang" else 60.5, line)
    turn = pc.lane()["turns"][0]
    assert (turn["ring"], turn["ring_why"]) == (ring, why)


def test_a_turn_end_the_reconciler_published_late_is_not_a_missed_one(pc: Pc) -> None:
    pc.log(pc.decisions, 30, f"mailbox: turn-end for {SID}: skipped, within 45s of the last (12s)")
    pc.log(pc.events, 29, f"src.chief.lanes.reconcile: ✅ chief reconcile: turn-end published for {SID[:8]} "
                          "(demo#12); its hook never reported it")
    pc.handled(28, "e9")
    lane = pc.lane()
    assert lane["cause"] == "B"
    turn = lane["turns"][0]
    assert (turn["verdict"], turn["since_s"], turn["late_s"], turn["chief"]) == ("debounced", 12, 60, "handled")


def test_a_reconciled_turn_end_with_no_hook_line_says_the_hook_never_fired(pc: Pc) -> None:
    pc.log(pc.events, 20, f"src.chief.lanes.reconcile: ✅ chief reconcile: turn-end published for {SID[:8]} "
                          "(demo#12); its hook never reported it")
    pc.stamp(20)
    lane = pc.lane()
    assert [t["verdict"] for t in lane["turns"]] == ["no hook line"]
    assert lane["cause"] == "unknown" and "no logged turn" in lane["why"]


def test_a_quick_duplicate_does_not_blame_the_hook_for_a_later_hold(pc: Pc) -> None:
    pc.written(62, "e1")
    pc.log(pc.decisions, 61.8, f"mailbox: turn-end for {SID}: skipped, within 45s of the last (12s)")
    pc.written(61, "e2")
    pc.handled(60, "e1")
    pc.handled(60, "e2")
    assert pc.lane()["cause"] == "B"


def test_a_turn_end_dropped_a_moment_ago_is_not_yet_a_verdict(pc: Pc) -> None:
    pc.log(pc.decisions, 0.5, f"mailbox: turn-end for {SID}: skipped, within 45s of the last (9s)")
    assert pc.lane()["cause"] == "unknown"


def test_an_ended_lane_shows_its_end_and_no_idle_time(pc: Pc) -> None:
    pc.written(30, "e1")
    pc.handled(29, "e1")
    pc.stamp(20, "session-end")
    lane = pc.lane()
    assert (lane["ended"], lane["idle_s"], lane["why"]) == (
        "the lane ended", None, "published and handled, then quiet 10m")


def test_a_dispatched_lane_with_no_turn_end_is_unknown(pc: Pc) -> None:
    at = NOW.astimezone(timezone.utc) - timedelta(minutes=5)
    pc.registry.write_text(json.dumps({
        SID: {"repo": "demo", "number": 12, "dispatched_at": at.strftime("%Y-%m-%dT%H:%M:%SZ")},
        "old": {"repo": "demo", "number": 1, "dispatched_at": "2020-01-01T00:00:00Z"},
    }), encoding="utf-8")
    lane = pc.lane()
    assert (lane["lane"], lane["cause"], lane["turns"]) == ("demo#12", "unknown", [])


def test_a_stamp_no_line_explains_is_unknown(pc: Pc) -> None:
    pc.written(60, "e1")
    pc.handled(59, "e1")
    pc.stamp(10)
    lane = pc.lane()
    assert lane["cause"] == "unknown"
    assert lane["turns"][0]["verdict"] == "unknown"


@pytest.mark.parametrize(("broken", "name"), [
    ("decisions", "hook log"), ("events", "event log"), ("inbox", "turn-end stamps"),
])
def test_an_unreadable_source_makes_a_clean_lane_unknown(pc: Pc, monkeypatch, broken: str, name: str) -> None:
    pc.written(60, "e1")
    pc.handled(59, "e1")
    pc.stamp(60)
    assert pc.lane()["cause"] == "B"
    if broken == "inbox":
        real = Path.iterdir
        monkeypatch.setattr(Path, "iterdir", lambda p: (_ for _ in ()).throw(PermissionError()) if p == pc.inbox else real(p))
    else:
        path, real_tail = getattr(pc, broken), wake_trail.tail_lines

        def tail(target: Path) -> list:
            if target == path:
                raise PermissionError("locked")
            return real_tail(target)

        monkeypatch.setattr(wake_trail, "tail_lines", tail)
    trail = pc.trail()
    assert trail["unreadable"] == [name]
    assert [lane["cause"] for lane in trail["lanes"]] == ["unknown"]


def test_an_unreadable_doorbell_or_registry_is_named_and_a_ring_is_unknown(pc: Pc) -> None:
    pc.written(60, "e1")
    pc.handled(59, "e1")
    pc.doorbell.unlink()
    pc.registry.write_text("{", encoding="utf-8")
    trail = pc.trail()
    assert trail["unreadable"] == ["doorbell log", "lane marks"]
    assert trail["lanes"][0]["turns"][0]["ring"] == "unknown"


def test_the_newest_lanes_and_turns_are_kept_and_old_ones_left_out(pc: Pc) -> None:
    pc.written(25 * 60, "old", sid="yesterday")
    for n in range(wake_trail.MAX_LANES + 2):
        pc.written(100 - n, f"e{n}", sid=f"lane{n:04d}")
    for n in range(wake_trail.MAX_TURNS + 1):
        pc.written(9 - n, f"t{n}", sid=SID)
    trail = pc.trail()
    assert (len(trail["lanes"]), trail["more"]) == (wake_trail.MAX_LANES, 3)
    assert len(trail["lanes"][0]["turns"]) == wake_trail.MAX_TURNS
    assert trail["lanes"][0]["earlier"] == 1


def test_the_trail_covers_only_the_window_asked_for(pc: Pc) -> None:
    for minutes_ago in (10, 50, 170, 200):
        pc.written(minutes_ago, f"e{minutes_ago}", sid=f"lane{minutes_ago:04d}")
    shown = {}
    for minutes in (15, 60, 180):
        trail = pc.trail(minutes)
        assert (trail["built_at"], trail["minutes"]) == ("2026-03-04T12:00:00", minutes)
        shown[minutes] = [lane["turns"][0]["at"][11:16] for lane in trail["lanes"]]
    assert shown == {15: ["11:50"], 60: ["11:50", "11:10"], 180: ["11:50", "11:10", "09:10"]}


def test_what_was_logged_before_the_window_still_explains_a_lane_in_it(pc: Pc) -> None:
    skipped = f"mailbox: turn-end for {SID}: skipped, within 45s of the last (12s)"
    pc.written(70, "e1")
    pc.log(pc.decisions, 15.5, skipped)
    pc.log(pc.events, 14.5, f"src.chief.lanes.reconcile: ✅ chief reconcile: turn-end published for {SID[:8]} "
                            "(demo#12); its hook never reported it")
    lane = pc.trail(15)["lanes"][0]
    assert (lane["lane"], lane["earlier"]) == ("demo#12", 0)
    assert [(t["verdict"], t["late_s"]) for t in lane["turns"]] == [("debounced", 60)]


def test_a_lane_that_only_ended_in_the_window_does_not_claim_it_never_had_a_turn(pc: Pc) -> None:
    pc.written(100, "e1")
    pc.stamp(5, "session-end")
    lane = pc.trail(15)["lanes"][0]
    assert (lane["turns"], lane["why"]) == ([], "no turn end in this window")


@pytest.mark.parametrize(("lines", "why"), [
    ([(60.9, "chief doorbell skip: chief status unknown, its screen unreadable (idle=None status=unknown)")],
     "chief status unknown, its screen unreadable"),
    ([(60.9, "chief doorbell skip: chief not idle (working) (idle=False status=working)"),
      (60.5, "chief doorbell skip: fallback skip: nothing waiting (idle=False status=working)")],
     "chief read as working"),
    # Logged before the publish and unchanged since, so never logged again.
    ([(65, "chief doorbell skip: off")], "the doorbell is off"),
    ([(65, "chief doorbell skip: composer dirty (idle=True)"), (62, "chief doorbell skip: mailbox empty (idle=None)")],
     None),
    ([(65, "chief doorbell skip: composer dirty (idle=True)"), (62, "chief doorbell rang, submit confirmed after=0s ")],
     None),
    ([(59, "chief doorbell skip: composer dirty (idle=True)")], None),
])
def test_no_ring_says_what_held_it(pc: Pc, lines, why) -> None:
    pc.written(61, "e1")
    pc.handled(60, "e1")
    for minutes_ago, line in lines:
        pc.log(pc.doorbell, minutes_ago, "app.webapp.chief_doorbell: 🔕 " + line)
    turn = pc.lane()["turns"][0]
    assert (turn["ring"], turn["ring_why"]) == ("none", why)
