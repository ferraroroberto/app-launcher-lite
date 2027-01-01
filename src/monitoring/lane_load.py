"""Each live session's share of this machine's CPU, from the hub's lane figures.

The hub-lite attributes CPU and memory to a *lane*, the process tree a session
host started, and names it by the launcher session id.

**No reading is its own state.** A hub that is off, on another machine,
unreachable or whose sample is not ``ok``, a lane that is not listed and an
unread figure all give ``None``, never zero.

:func:`machine` passes on the hub's totals for the whole machine by owner,
from the latest sample, unsmoothed. It is the only source of the machine's CPU
percent on the page: :func:`header_reading` puts it into the header's reading.

The figure is the mean of the samples of the last :data:`SMOOTH_SECONDS`.
``hot`` turns on above :data:`HOT_ABOVE` and off only below
:data:`COOL_BELOW`, so a lane hovering at the line does not flicker.

The hub lists no processes, so :func:`processes` reads them here: the agent
processes that carry the session id and everything under them.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

import psutil

from src.clients import hub_lanes
from src.system_load import display_name

logger = logging.getLogger(__name__)

SESSION_ENV = "APP_LAUNCHER_SESSION_ID"
HOT_ABOVE = 25.0
COOL_BELOW = 20.0
SMOOTH_SECONDS = 10.0
#: A lane unseen this long starts over: an old ``hot`` says nothing about now.
_FORGET_SECONDS = 30.0
_OK_CACHE_SECONDS = 4.0
_FAILED_CACHE_SECONDS = 10.0
# The process names that can be an agent's own process. Reading an environment
# costs a handle per process, so only these are asked.
_AGENT_NAMES = frozenset({"copilot", "node"})
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_PROCESSES = 40
# The window a process's CPU time is compared over.
_CPU_WINDOW_SECONDS = 0.5
# The hub's owner types, as the launcher groups them. An unknown owner and CPU
# no process was read for are "other": neither is a lane, Job or app.
_OWNER_GROUPS = (
    ("lane", ("lane",)), ("job", ("job",)), ("app", ("app",)),
    ("other", ("other", "unknown", "unseen")), ("idle", ("idle",)),
)

_lock = threading.Lock()
_lanes: Optional[Dict[str, Any]] = None
_lanes_until = 0.0
# session id -> {"samples": [(sampled_at, percent)], "hot": bool, "seen": monotonic}
_smoothed: Dict[str, Dict[str, Any]] = {}
_was_unknown = False


def _is_local(base_url: str) -> bool:
    """A hub elsewhere measures another machine: its lanes are not ours."""
    return (urlsplit(base_url).hostname or "") in _LOCAL_HOSTS


def _note(unknown: bool, why: str) -> None:
    global _was_unknown
    if unknown and not _was_unknown:
        logger.info("⚠️ lane load unknown: %s", why)
    elif _was_unknown and not unknown:
        logger.info("✅ lane load readable again")
    _was_unknown = unknown


def _read_lanes(base_url: str, now: float) -> Optional[Dict[str, Any]]:
    """The hub's lane sample when it is usable, else ``None``. Cached."""
    global _lanes, _lanes_until
    with _lock:
        if now < _lanes_until:
            return _lanes
    why = ""
    try:
        body = hub_lanes.lanes(base_url)
    except hub_lanes.HubLanesError as exc:
        body, why = None, str(exc)
    usable = (
        isinstance(body, dict) and body.get("reading") == "ok"
        and isinstance(body.get("lanes"), list)
        and isinstance(body.get("ts"), (int, float))
    )
    if not usable and not why:
        why = str(body.get("reason") if isinstance(body, dict) else "not a lane sample")
    with _lock:
        _note(not usable, why)
        _lanes = body if usable else None
        _lanes_until = now + (_OK_CACHE_SECONDS if usable else _FAILED_CACHE_SECONDS)
        return _lanes


def _smooth(key: str, sampled_at: float, percent: float, now: float) -> Tuple[float, bool]:
    with _lock:
        state = _smoothed.get(key)
        if state is None or now - state["seen"] > _FORGET_SECONDS:
            state = _smoothed[key] = {"samples": [], "hot": False, "seen": now}
        state["seen"] = now
        samples = [s for s in state["samples"] if 0 <= sampled_at - s[0] < SMOOTH_SECONDS]
        if not samples or samples[-1][0] != sampled_at:
            samples.append((sampled_at, percent))
        state["samples"] = samples
        mean = sum(s[1] for s in samples) / len(samples)
        if mean > HOT_ABOVE:
            state["hot"] = True
        elif mean < COOL_BELOW:
            state["hot"] = False
        for gone in [k for k, v in _smoothed.items() if now - v["seen"] > _FORGET_SECONDS]:
            del _smoothed[gone]
        return mean, state["hot"]


def _reading(row: Mapping[str, Any], sampled_at: float, now: float) -> Optional[Dict[str, Any]]:
    percent, cores, memory = row.get("cpu_percent"), row.get("core_count"), row.get("memory_mb")
    if not isinstance(percent, (int, float)) or not isinstance(cores, int) or cores < 1:
        return None
    mean, hot = _smooth(str(row.get("session_id")), sampled_at, max(0.0, min(100.0, float(percent))), now)
    return {
        "percent": round(mean),
        "hot": hot,
        "cores_used": round(mean * cores / 100.0, 1),
        "cores": cores,
        "memory_mb": round(memory) if isinstance(memory, (int, float)) else None,
    }


def readings(
    base_url: str,
    session_ids: Iterable[str],
    now: Optional[float] = None,
) -> Dict[str, Dict[str, Any]]:
    """``{session_id: reading}`` for the sessions that have one.

    Blocking. A session missing from the answer is unknown.
    """
    wanted = {sid for sid in session_ids if sid}
    if not wanted or not base_url or not _is_local(base_url):
        return {}
    now = time.monotonic() if now is None else now
    body = _read_lanes(base_url, now)
    if body is None:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for row in body["lanes"]:
        sid = str(row.get("session_id") or "") if isinstance(row, dict) else ""
        if sid not in wanted:
            continue
        reading = _reading(row, float(body["ts"]), now)
        if reading is not None:
            out[sid] = reading
    return out


def _percent_of(entry: Any) -> Optional[float]:
    value = entry.get("cpu_percent") if isinstance(entry, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0.0, min(100.0, float(value)))


def machine(base_url: str, now: Optional[float] = None) -> Dict[str, Any]:
    """The machine's CPU and its split by owner, from the hub's totals. Blocking.

    ``state`` is ``ok`` or ``unknown``; an incomplete answer is ``unknown`` as a
    whole, so a missing owner never reads as zero.
    """
    unknown = {"state": "unknown", "percent": None, "owners": None}
    if not base_url or not _is_local(base_url):
        return unknown
    body = _read_lanes(base_url, time.monotonic() if now is None else now)
    if body is None:
        return unknown
    owners = body.get("owners")
    total = _percent_of(body.get("machine"))
    if not isinstance(owners, dict) or total is None:
        return unknown
    sums: Dict[str, float] = {}
    for group, kinds in _OWNER_GROUPS:
        parts = [_percent_of(owners.get(kind)) for kind in kinds]
        if any(part is None for part in parts):
            return unknown
        sums[group] = sum(parts)
    return {"state": "ok", "percent": round(total), "owners": _whole_shares(sums, round(total))}


def _whole_shares(sums: Mapping[str, float], percent: int) -> List[Dict[str, Any]]:
    """Whole-number shares that add up to the number shown: the busy owners to
    ``percent``, idle to the rest. The largest fractions take the spare points.
    A share under one point that takes none stays as read, shown as "<1%"."""
    busy = [group for group in sums if group != "idle"]
    shares = {group: int(sums[group]) for group in busy}
    spare = max(0, percent - sum(shares.values()))
    for group in sorted(busy, key=lambda g: sums[g] - shares[g], reverse=True)[:spare]:
        shares[group] += 1
    out = [{"id": group, "percent": shares[group] or round(sums[group], 1)} for group in busy]
    return out + [{"id": "idle", "percent": 100 - percent}]


def header_reading(sampled: Mapping[str, Any], cpu: Mapping[str, Any]) -> Dict[str, Any]:
    """The ``GET /api/system/load`` body: the sampler's rows and level around the
    hub's ``cpu``. The sampler's own percent is dropped, never a fallback, and
    "everything else" is what the rows leave of the hub's total."""
    body = {key: value for key, value in sampled.items() if key != "cpu_percent"}
    cores = body.get("cores")
    body["other_cores"] = None
    if cpu.get("state") == "ok" and cores:
        listed = sum(row["cores"] for row in body.get("top") or [])
        body["other_cores"] = round(max(0.0, cpu["percent"] * cores / 100.0 - listed), 2)
    body["cpu"] = dict(cpu)
    return body


def _lane_processes(sid: str) -> List[psutil.Process]:
    """The session's agent processes and everything under them. Blocking."""
    found: Dict[int, psutil.Process] = {}
    for proc in psutil.process_iter(["name"]):
        name = (proc.info.get("name") or "").lower()
        if name.rsplit(".", 1)[0] not in _AGENT_NAMES or proc.pid in found:
            continue
        try:
            if proc.environ().get(SESSION_ENV) != sid:
                continue
            tree = [proc, *proc.children(recursive=True)]
        except (psutil.Error, OSError):
            continue   # ended, or another user's process: not one of ours
        for member in tree:
            found[member.pid] = member
    return list(found.values())


def _cpu_seconds(proc: psutil.Process) -> Optional[float]:
    try:
        times = proc.cpu_times()
    except (psutil.Error, OSError):
        return None
    return times.user + times.system


def _row(proc: psutil.Process, before: Optional[float], elapsed: float, cores: int) -> Optional[Dict[str, Any]]:
    """One process's line, or ``None`` when it has ended. No path or command line."""
    try:
        image = proc.name()
    except (psutil.Error, OSError):
        return None
    try:
        name = display_name(image, proc.cmdline())
    except (psutil.Error, OSError):
        name = display_name(image, [])
    after = _cpu_seconds(proc)
    percent = None
    if before is not None and after is not None and elapsed > 0:
        percent = round(100.0 * max(0.0, after - before) / elapsed / cores, 1)
    try:
        memory = round(proc.memory_full_info().uss / (1024 * 1024), 1)
    except (psutil.Error, OSError, AttributeError):
        memory = None
    return {"pid": proc.pid, "name": name, "entry": None, "cpu_percent": percent, "memory_mb": memory}


def processes(sid: str) -> Dict[str, Any]:
    """The processes of one session's lane, busiest first. Blocking.

    ``state`` is ``ok`` or ``unknown``; only ``ok`` carries a list.
    """
    unknown = {"state": "unknown", "processes": None}
    try:
        members = _lane_processes(sid)
    except (psutil.Error, OSError) as exc:
        logger.warning("⚠️ lane load: the process list could not be read: %s", exc)
        return unknown
    if not members:
        return unknown
    started = time.monotonic()
    before = {proc.pid: _cpu_seconds(proc) for proc in members}
    time.sleep(_CPU_WINDOW_SECONDS)
    elapsed = time.monotonic() - started
    cores = psutil.cpu_count(logical=True) or 1
    rows = [r for r in (_row(p, before[p.pid], elapsed, cores) for p in members) if r is not None]
    rows.sort(key=lambda r: (r["cpu_percent"] or 0.0, r["memory_mb"] or 0.0), reverse=True)
    return {"state": "ok", "processes": rows[:_MAX_PROCESSES], "total": len(rows)}


def reset() -> None:
    """Drop the cache and the smoothing history."""
    global _lanes, _lanes_until, _was_unknown
    with _lock:
        _smoothed.clear()
        _lanes, _lanes_until = None, 0.0
        _was_unknown = False
