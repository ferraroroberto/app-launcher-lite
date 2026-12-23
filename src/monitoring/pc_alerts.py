"""The PC load alerts the owner has cleared: what the hub flags, minus what was seen.

The hub (:mod:`src.clients.hub_health`) keeps an exhaustion event in its verdict
for as long as its lookback lasts, so an alert already acted on would keep
reading "Needs action". A clear is kept here, on this machine and not in the hub
(``webapp/pc-load-cleared.json``, gitignored, atomically replaced), so it survives a
restart and changes only what the PC load window shows.

What a clear covers:

* **An event** (an exhaustion the PC logged): that event. A later one has a
  later time, or raises the count, and shows.
* **A live condition** (a percent, a process, a disk): the stretch it is over its
  limit now. Once a confirmed reading no longer carries it the clear is dropped,
  so the next crossing shows. The hub is therefore read while such a clear is
  held even with no page open (:meth:`ClearedAlerts.watching`); otherwise a drop
  and a new crossing would pass unseen. Until it drops it is listed under
  ``still_over``, never passed off as fine.
* Either way only up to the level that was cleared: a watch that becomes an act shows.

A verdict that could not be confirmed is never touched: it drops no clear, and
no clear turns ``unknown`` into ``ok``. A file that cannot be read means nothing
is cleared, so the alerts show again.
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
CLEARED_FILE = PROJECT_ROOT / "webapp" / "pc-load-cleared.json"

_RANK = {"ok": 0, "unknown": 1, "watch": 2, "act": 3}
# local-llm-hub-lite folds a protocol's events into one finding that gives only
# the newest one's age, in whole minutes: its time is known to within a minute.
_EVENTS_SUFFIX = "_exhaustion"
_AGE = re.compile(r"\b(?:(\d+) min ago|just now)\b")
_EVENT_SLACK_S = 60.0
# A disk finding names its drives only at the start of its sentence.
_DRIVES = re.compile(r"[A-Z]:(?:, [A-Z]:)*")
# A sheet, not a log: the rest show as the first ones are cleared.
_MAX_SHOWN = 8
# The hub appends its evidence to an event's sentence; a row shows the start of it.
_MAX_TEXT = 240


class AlertGone(LookupError):
    """The alert asked to be cleared is not in the current reading."""


def _number(value: Any) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _event_time(raw: Dict[str, Any], metric: str, reason: str, sampled_at: Optional[float]) -> Optional[float]:
    """When the event behind a finding happened; ``None`` for a live condition."""
    ts = _number(raw.get("ts"))
    if ts is not None or not metric.endswith(_EVENTS_SUFFIX) or sampled_at is None:
        return ts
    age = _AGE.search(reason)
    return None if age is None else sampled_at - 60.0 * int(age.group(1) or 0)


def parse_findings(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The hub's findings with a stable ``id`` each. A level this app does not
    know reads ``unknown``, so it can never be taken for fine."""
    rows = body.get("findings")
    out: List[Dict[str, Any]] = []
    for raw in rows if isinstance(rows, list) else []:
        if not isinstance(raw, dict):
            continue
        metric = str(raw.get("metric") or "alert")
        reason = " ".join(str(raw.get("reason") or metric).split())
        level = raw.get("level")
        parts = [metric]
        if raw.get("kind") == "process":
            parts += [str(raw.get("process")), str(raw.get("pid"))]
        elif raw.get("kind") == "disk":
            drives = _DRIVES.match(reason)
            parts += [drives.group(0)] if drives else []
        if _number(raw.get("ts")) is not None:
            parts.append(f"{raw['ts']:.0f}")
        out.append({
            "id": "|".join(parts),
            "level": level if level in _RANK else "unknown",
            "reason": reason[:_MAX_TEXT],
            "fix": raw["fix"][:_MAX_TEXT] if isinstance(raw.get("fix"), str) else None,
            "event_ts": _event_time(raw, metric, reason, _number(body.get("sampled_at"))),
            "count": _number(raw.get("value")) if metric.endswith(_EVENTS_SUFFIX) else None,
        })
    return out


def _covers(clear: Dict[str, Any], finding: Dict[str, Any]) -> bool:
    if _RANK[finding["level"]] > _RANK.get(str(clear.get("level")), 0):
        return False
    seen_ts, seen_count = _number(clear.get("event_ts")), _number(clear.get("count"))
    if finding["event_ts"] is not None and seen_ts is not None and finding["event_ts"] > seen_ts + _EVENT_SLACK_S:
        return False
    return finding["count"] is None or seen_count is None or finding["count"] <= seen_count


class ClearedAlerts:
    """The cleared alerts of this machine, read once and written on change."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = Path(path or CLEARED_FILE)
        self._lock = threading.Lock()
        raw = read_json_or(self._path, {}, "cleared PC load alerts", expect=dict)
        self._clears: Dict[str, Dict[str, Any]] = {k: v for k, v in raw.items() if isinstance(v, dict)}

    def _save(self, clears: Dict[str, Dict[str, Any]]) -> None:
        runtime_files.make_dirs(self._path.parent)
        atomic_write_json(self._path, clears)
        self._clears = clears

    def watching(self) -> bool:
        """Whether a live condition is cleared, so its end must be seen."""
        with self._lock:
            return any(c.get("event_ts") is None for c in self._clears.values())

    def clear(self, reading: Optional[Dict[str, Any]], alert_id: str) -> None:
        """Clear one alert of ``reading``. Raises :class:`AlertGone` when it is
        not there, :class:`OSError` when it cannot be saved."""
        findings = (reading or {}).get("findings") or []
        found = next((f for f in findings if f["id"] == alert_id and f["level"] in ("watch", "act")), None)
        if found is None:
            raise AlertGone(alert_id)
        with self._lock:
            self._save({**self._clears, alert_id: {k: found[k] for k in ("level", "event_ts", "count")}})
        logger.info("ℹ️ PC load alert cleared: %s (%s): %s", alert_id, found["level"], found["reason"])

    def observe(self, reading: Dict[str, Any]) -> None:
        """Drop the clears a confirmed ``reading`` has outlived."""
        if reading.get("verdict") not in ("ok", "watch", "act"):
            return
        findings = {f["id"]: f for f in reading.get("findings") or []}
        with self._lock:
            kept: Dict[str, Dict[str, Any]] = {}
            for alert_id, clear in self._clears.items():
                finding = findings.get(alert_id)
                if finding is None or not _covers(clear, finding):
                    logger.info("ℹ️ PC load alert clear dropped: %s (%s)", alert_id,
                                "over" if finding is None else "raised again")
                    continue
                # Old events leave the hub's count, so a new one is a rise from the lowest seen.
                kept[alert_id] = {**clear, "count": finding["count"]}
            if kept == self._clears:
                return
            try:
                self._save(kept)
            except OSError as exc:
                self._clears = kept
                logger.warning("⚠️ cleared PC load alerts not saved: %s", exc.__class__.__name__)

    def view(self, reading: Dict[str, Any]) -> Dict[str, Any]:
        """``reading`` as the window shows it: the verdict of what is not cleared,
        those ``alerts``, and the cleared ones ``still_over`` their limit."""
        out = {k: v for k, v in reading.items() if k != "findings"}
        findings = reading.get("findings") or []
        with self._lock:
            hidden = [f for f in findings if f["id"] in self._clears and _covers(self._clears[f["id"]], f)]
        left = sorted((f for f in findings if f not in hidden), key=lambda f: -_RANK[f["level"]])
        out["alerts"] = [{k: f[k] for k in ("id", "level", "reason", "fix")}
                         for f in left if f["level"] in ("watch", "act")][:_MAX_SHOWN]
        out["still_over"] = [f["reason"] for f in hidden if f["event_ts"] is None][:_MAX_SHOWN]
        # A verdict worse than every finding has a cause no clear covers.
        explained = max((_RANK[f["level"]] for f in findings), default=0) >= _RANK[reading["verdict"]]
        if not hidden or not explained:
            return out
        verdict = left[0]["level"] if left else "ok"
        worst = [f for f in left if f["level"] == verdict]
        more = f" (+{len(left) - 1} more)" if len(left) > 1 else ""
        out.update(
            verdict=verdict, why="hub" if verdict == "unknown" else None,
            reason=worst[0]["reason"] + more if worst else None,
            fix=next((f["fix"] for f in worst if f["fix"]), None),
        )
        return out
