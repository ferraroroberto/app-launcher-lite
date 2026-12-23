"""The launcher's own health behind the page header's health light.

Three facts, read in the background and served from memory with the CPU reading
(``GET /api/system/load``), so the light costs no request of its own:

* **session host**: one ``/healthz`` probe;
* **last forced restart**: the tray's newest record (:mod:`src.monitoring.heal_incidents`);
* **chief doorbell**: the rings of the last hour, from ``chief-doorbell.log``, which
  outlives a webapp restart.

The level is ``danger`` while the session host does not answer, ``attention`` after a
forced restart or an undelivered ring in the last hour, ``unknown`` when neither holds
but a fact could not be read, and ``ok`` only when all three were read and are fine.
The webapp cannot report its own outage: the page turns the light red when its poll
gets no answer.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src import diagnostics_bundle
from src.chief.lanes import ring_log
from src.chief.lanes.wake_trail import DOORBELL_LOG_NAME
from src.monitoring import heal_incidents
from src.monitoring.listeners_sampler import ListenersSampler, Reading
from src.request_timing import TimedExecutor
from src.supervisor import DOWN, OK, Probe
from src.supervisor.parts import probe_session_host

logger = logging.getLogger(__name__)

RECENT = timedelta(hours=1)
#: The page asks every 10 s; a tick under that keeps each answer from the last poll or two.
TICK_SECONDS = 8.0
#: An hour of doorbell lines is a few KB; the cap keeps a tick cheap on a grown log.
LOG_TAIL_BYTES = 256 * 1024

POOL = TimedExecutor("launcher-health-sample", max_workers=1)


def restart_fact(now: datetime) -> Dict[str, Any]:
    """The newest forced restart: ``none``, ``recent``, ``old`` or ``unknown``. ``now`` is aware."""
    rows = heal_incidents.read_known()
    if rows is None:
        return {"state": "unknown"}
    if not rows:
        return {"state": "none"}
    row = {k: diagnostics_bundle.redact(v) for k, v in heal_incidents.page_row(rows[0]).items()}
    fact = {"at": row["at"], "cause": row["cause"], "outcome": row["outcome"]}
    try:
        recent = now - datetime.fromisoformat(row["at"]) <= RECENT
    except (TypeError, ValueError):
        # An unstamped record may be from this hour, so it is not called old.
        return {"state": "unknown", **fact}
    return {"state": "recent" if recent else "old", **fact}


def _ring_lines(log: Path, start: datetime, now: datetime) -> Tuple[List[Tuple[datetime, str]], bool]:
    """The stamped lines since ``start``, and whether the read reaches back that far."""
    stamped: List[Tuple[datetime, str]] = []
    # A log that rolled inside the hour keeps the hour's start in its ``.1``.
    for path in (log, log.with_name(log.name + ".1")):
        try:
            size = path.stat().st_size
            lines = diagnostics_bundle.tail_lines(path, LOG_TAIL_BYTES)
        except FileNotFoundError:
            if path == log:
                raise
            return stamped, True
        found = [(at, ln) for ln in lines if (at := diagnostics_bundle.parse_stamp(ln, now))]
        stamped = [(at, ln) for at, ln in found if at >= start] + stamped
        if found and found[0][0] < start:
            return stamped, True
        if size > LOG_TAIL_BYTES:
            return stamped, False
    return stamped, True


def doorbell_fact(log: Path, switched_on: bool, now: datetime) -> Dict[str, Any]:
    """The last hour's rings: ``ok``, ``failing``, ``off`` or ``unknown``. ``now`` is naive local,
    the clock the log's stamps use."""
    try:
        lines, whole_hour = _ring_lines(log, now - RECENT, now)
    except OSError as exc:
        if not switched_on:
            return {"state": "off"}
        logger.debug("launcher health: doorbell log unreadable (%s)", type(exc).__name__)
        return {"state": "unknown"}
    lost = [(at, line) for at, line in lines if ring_log.RING_LOST.search(line)]
    rings = len(lost) + sum(1 for _, line in lines if ring_log.RANG.search(line))
    if lost:
        last_at, last_line = max(lost)
        return {"state": "failing", "failed": len(lost), "rings": rings,
                "last_failed_at": last_at.astimezone().isoformat(timespec="seconds"),
                "last_why": ring_log.read_why(last_line)}
    if not switched_on:
        return {"state": "off"}
    return {"state": "ok" if whole_hour else "unknown", "failed": 0, "rings": rings}


def level(host: Dict[str, Any], restart: Dict[str, Any], doorbell: Dict[str, Any]) -> str:
    if host["state"] == DOWN:
        return "danger"
    if restart["state"] == "recent" or doorbell["state"] == "failing":
        return "attention"
    if host["state"] != OK or "unknown" in (restart["state"], doorbell["state"]):
        return "unknown"
    return "ok"


def read(
    cfg: Any,
    *,
    probe: Callable[[int], Probe] = probe_session_host,
    log_dir: Path = diagnostics_bundle.LOG_DIR,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """All three facts and their level. Blocking: the sampler runs it on its own thread."""
    now = now or datetime.now().astimezone()
    found = probe(cfg.session_host_port)
    host = {"state": found.state, "detail": found.reason}
    restart = restart_fact(now)
    # The fallback wake rings the same line under its own setting.
    switched_on = bool(getattr(cfg, "chief_doorbell", False) or getattr(cfg, "chief_fallback_minutes", 0))
    doorbell = doorbell_fact(log_dir / DOORBELL_LOG_NAME, switched_on, now.astimezone().replace(tzinfo=None))
    return {"level": level(host, restart, doorbell), "why": None,
            "session_host": host, "restart": restart, "doorbell": doorbell}


def payload(reading: Reading[Dict[str, Any]]) -> Dict[str, Any]:
    """What the page gets: the facts, or ``unknown`` with why there are none."""
    if reading.value is not None:
        return reading.value
    return {"level": "unknown", "why": reading.reason or "error"}


def build_sampler(
    cfg: Callable[[], Any], *, executor: Any = POOL, clock: Callable[[], float] = time.monotonic
) -> ListenersSampler[Dict[str, Any]]:
    """The background read, awake only while a page polls. ``cfg`` is asked at each read."""
    return ListenersSampler(
        lambda: read(cfg()), executor=executor, clock=clock,
        tick_s=TICK_SECONDS, max_age_s=3 * TICK_SECONDS, label="launcher health",
    )
