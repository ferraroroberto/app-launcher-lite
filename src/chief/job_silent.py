"""Warn the owner and the chief that a running Job has gone quiet.

The run watchdog kills a run after ``no_output_seconds`` without output and
publishes ``job-failed``; until then nobody hears about a jam. This is the
early warning: one ``kind: "job-silent"`` v2 event per run, raised when the
run has been quiet for half that bound and is still running, plus a Board web
push to each device with Job failed on.

The envelope is :func:`src.chief.job_failed.build_event`'s with
``outcome: "silent"`` and no exit code (the run is still going), plus
``quiet_seconds`` (how long it had been quiet) and ``bound_seconds`` (when the
watchdog ends it). A reader that does not know the kind renders it as-is.

The chief event keeps the job-failed preconditions: ``chief_job_failures`` on,
the canonical instance, a live chief. The push is independent of them and has
its own gates (:func:`src.web_push.notify`). Best-effort: every failure is
logged and swallowed, and the run is never touched.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from src import instance_role, web_push
from src.chief import job_failed
from src.chief_session_end import publish as publish_event

logger = logging.getLogger(__name__)

KIND = "job-silent"
EVENT_NAME = "JobSilent"
OUTCOME = "silent"


def _minutes(seconds: float) -> str:
    return f"{max(int(seconds), 0) // 60}min"


def build_event(
    cfg: Any, job: Any, run_dir: Path, *, quiet_seconds: float, bound_seconds: float
) -> dict:
    event = job_failed.build_event(cfg, job, run_dir, exit_code=None, outcome=OUTCOME)
    event.update(
        kind=KIND,
        event=EVENT_NAME,
        quiet_seconds=int(quiet_seconds),
        bound_seconds=int(bound_seconds),
    )
    return event


def _publish_to_chief(
    cfg: Any, job: Any, run_dir: Path, *, quiet_seconds: float, bound_seconds: float
) -> Optional[Path]:
    if getattr(cfg, "chief_job_failures", False) is not True:
        return None
    canonical, reason = instance_role.canonical_instance()
    if not canonical:
        logger.info(f"ℹ️ job-silent event skipped: non-canonical instance ({reason})")
        return None
    if job_failed.chief_live(cfg, KIND) is not True:
        return None
    return publish_event(
        Path(cfg.chief_inbox_dir),
        build_event(cfg, job, run_dir, quiet_seconds=quiet_seconds, bound_seconds=bound_seconds),
    )


def _push_to_devices(job: Any, run_dir: Path, *, quiet_seconds: float, bound_seconds: float) -> None:
    web_push.notify(
        web_push.KIND_FAILED, f"job-silent:{job.id}:{run_dir.name}",
        f"Board: {job.name} is quiet",
        f"run={run_dir.name} quiet for {_minutes(quiet_seconds)}, "
        f"ends at {_minutes(bound_seconds)}",
        "/?board=other",
    )


def publish_job_silent(
    cfg: Any, job: Any, run_dir: Path, *, quiet_seconds: float, bound_seconds: float
) -> Optional[Path]:
    """Raise the early warning for one run; the chief event's path, else ``None``."""
    path: Optional[Path] = None
    try:
        path = _publish_to_chief(
            cfg, job, run_dir, quiet_seconds=quiet_seconds, bound_seconds=bound_seconds
        )
    except Exception as exc:  # noqa: BLE001 — best effort
        logger.warning(f"⚠️ job-silent event for {job.id} not published: {exc}")
    try:
        _push_to_devices(job, run_dir, quiet_seconds=quiet_seconds, bound_seconds=bound_seconds)
    except Exception as exc:  # noqa: BLE001 — best effort
        logger.warning(f"⚠️ job-silent push for {job.id} not sent: {exc}")
    if path is not None:
        logger.info(f"✅ job-silent event for {job.id} run {run_dir.name} → {path.name}")
    return path
