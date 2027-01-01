"""Unit tests for :mod:`src.monitoring.lane_load`.

A session's CPU reading must be unknown (absent) whenever it cannot be
established, never zero; and ``hot`` must hold between its two thresholds.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Sequence

import psutil
import pytest

from src.monitoring import lane_load

HUB = "http://127.0.0.1:8020"


def _lane(sid: str, percent: Any, memory: Any = 3000.0) -> Dict[str, Any]:
    return {"session_id": sid, "cpu_percent": percent, "core_count": 16, "memory_mb": memory}


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """A fake hub; tests set ``lanes``, ``at`` and ``reading``."""
    lane_load.reset()
    state: Dict[str, Any] = {"lanes": [], "at": 100.0, "reading": "ok"}
    monkeypatch.setattr(lane_load.hub_lanes, "lanes", lambda base: {
        "reading": state["reading"], "ts": state["at"], "lanes": state["lanes"]})
    yield state
    lane_load.reset()


def _read(hub: Dict[str, Any], percent: float, now: float) -> Dict[str, Any]:
    hub["lanes"] = [_lane("alpha", percent)]
    hub["at"] = now
    return lane_load.readings(HUB, ["alpha"], now=now)["alpha"]


def test_a_lane_is_matched_by_session_id(hub: Dict[str, Any]) -> None:
    hub["lanes"] = [_lane("alpha", 25.0), _lane("beta", 50.0, None), _lane("delta", None)]
    got = lane_load.readings(HUB, ["alpha", "beta", "gamma", "delta"], now=0.0)
    assert got["alpha"] == {"percent": 25, "hot": False, "cores_used": 4.0, "cores": 16, "memory_mb": 3000}
    assert got["beta"]["memory_mb"] is None
    assert set(got) == {"alpha", "beta"}, "no lane, or an unread CPU, is no reading"


def test_hot_turns_on_above_25_and_off_only_below_20(hub: Dict[str, Any]) -> None:
    # 20 s apart: past the smoothing window, inside the history's lifetime.
    seen = [_read(hub, percent, at)["hot"] for at, percent in
            ((0, 25.0), (20, 26.0), (40, 22.0), (60, 19.0), (80, 24.0))]
    assert seen == [False, True, True, False, False]


def test_the_figure_is_the_mean_of_the_last_ten_seconds(hub: Dict[str, Any]) -> None:
    assert [_read(hub, p, at)["percent"] for at, p in ((0, 10.0), (5, 40.0), (15, 40.0))] == [10, 25, 40]


@pytest.mark.parametrize("case", ["hub warming", "hub elsewhere", "hub off", "lane not listed"])
def test_no_reading_is_absent_never_zero(hub: Dict[str, Any], case: str) -> None:
    hub["lanes"] = [_lane("alpha", 30.0)]
    base = HUB
    if case == "hub warming":
        hub["reading"] = "warming"
    elif case == "hub elsewhere":
        base = "http://192.168.1.20:8020"
    elif case == "hub off":
        base = ""
    else:
        hub["lanes"] = [_lane("other", 30.0)]
    assert lane_load.readings(base, ["alpha"], now=0.0) == {}


class _Proc:
    def __init__(self, pid: int, name: str, sid: str, cpu: float = 0.0, children: Sequence["_Proc"] = ()) -> None:
        self.pid, self._sid, self._name, self._cpu, self._children = pid, sid, name, cpu, list(children)
        self.info = {"name": name}
        self._calls = 0

    def environ(self) -> Dict[str, str]:
        if self._sid == "denied":
            raise psutil.AccessDenied(self.pid)
        return {lane_load.SESSION_ENV: self._sid}

    def children(self, recursive: bool) -> List["_Proc"]:
        return self._children

    def cpu_times(self) -> SimpleNamespace:
        self._calls += 1
        return SimpleNamespace(user=self._cpu * (self._calls - 1), system=0.0)

    def name(self) -> str:
        return self._name

    def cmdline(self) -> List[str]:
        return [self._name]

    def memory_full_info(self) -> SimpleNamespace:
        return SimpleNamespace(uss=2 * 1024 * 1024)


def test_processes_are_this_sessions_agent_tree_busiest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    child = _Proc(2, "git.exe", "", cpu=0.2)
    procs = [_Proc(1, "copilot.exe", "alpha", cpu=0.1, children=[child]),
             _Proc(3, "copilot.exe", "beta"), _Proc(4, "node.exe", "denied")]
    monkeypatch.setattr(lane_load.psutil, "process_iter", lambda attrs: iter(procs))
    monkeypatch.setattr(lane_load.time, "sleep", lambda seconds: None)
    got = lane_load.processes("alpha")
    assert [p["pid"] for p in got["processes"]] == [2, 1]
    assert got["processes"][0]["name"] == "git" and got["total"] == 2
    assert lane_load.processes("gamma") == {"state": "unknown", "processes": None}


_OWNERS = {"lane": 20.0, "job": 1.0, "app": 30.0, "other": 2.0, "unknown": 0.5, "unseen": 6.5, "idle": 40.0}


@pytest.mark.parametrize("missing", [None, "idle", "unseen", "machine"])
def test_the_machine_split_is_the_hubs_totals_or_wholly_unknown(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    lane_load.reset()
    owners = {k: {"cpu_percent": v} for k, v in _OWNERS.items() if k != missing}
    body = {"reading": "ok", "ts": 1.0, "lanes": [], "owners": owners,
            "machine": None if missing == "machine" else {"cpu_percent": 60.0}}
    monkeypatch.setattr(lane_load.hub_lanes, "lanes", lambda base: body)
    got = lane_load.machine(HUB, now=0.0)
    lane_load.reset()
    if missing:
        assert got == {"state": "unknown", "percent": None, "owners": None}
    else:
        assert got["state"] == "ok" and got["percent"] == 60
        assert [(o["id"], o["percent"]) for o in got["owners"]] == [
            ("lane", 20), ("job", 1), ("app", 30), ("other", 9), ("idle", 40)]


def test_the_shown_shares_add_up_to_the_shown_percent(monkeypatch: pytest.MonkeyPatch) -> None:
    lane_load.reset()
    # Rounded one by one these read 12 + 33 + 20, one over the 64% shown.
    split = {"lane": 11.6, "job": 0.2, "app": 32.6, "other": 19.5, "unknown": 0.0, "unseen": 0.0, "idle": 36.1}
    body = {"reading": "ok", "ts": 1.0, "lanes": [], "machine": {"cpu_percent": 63.9},
            "owners": {k: {"cpu_percent": v} for k, v in split.items()}}
    monkeypatch.setattr(lane_load.hub_lanes, "lanes", lambda base: body)
    got = lane_load.machine(HUB, now=0.0)
    lane_load.reset()
    shares = {o["id"]: o["percent"] for o in got["owners"]}
    assert got["percent"] == 64 and shares["idle"] == 36
    assert shares["lane"] + shares["app"] + shares["other"] == 64
    assert shares["job"] == 0.2, "under a point stays visible as <1%"


@pytest.mark.parametrize("cpu, other", [
    ({"state": "ok", "percent": 50}, 6.0),
    ({"state": "ok", "percent": 5}, 0.0),
    ({"state": "unknown", "percent": None}, None),
])
def test_the_headers_reading_takes_the_percent_from_the_hub_only(cpu, other) -> None:
    sampled = {"level": "normal", "cpu_percent": 81.0, "cores": 16, "top": [{"cores": 2.0}],
               "other_cores": 10.96}
    body = lane_load.header_reading(sampled, cpu)
    assert "cpu_percent" not in body, "the sampler's percent must never stand in"
    assert body["cpu"] == cpu and body["other_cores"] == other
