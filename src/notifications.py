"""Failure notifications for Jobs-tab runs.

A small protocol surface + the Pushover implementation; the executor
(:mod:`app.cli.commands.run_job_cmd`) calls :func:`build_notifier_from_config`
on finalisation and pushes when the run failed (or, optionally, when an
N-failure streak ticks over).

Two independent channels share this one finalisation hook (the second, the
chief mailbox event, lives in :mod:`src.chief.events.job_failed`):

* **Pushover (global)** — every job, gated by the master
  switch. Config keys live in :class:`src.webapp_config.WebappConfig`:

  * ``pushover_api_token`` / ``pushover_user_key`` — credentials.
    Missing creds → :class:`NoopNotifier`.
  * ``notify_on_failure`` — master switch (default off, so the feature
    ships dormant until the user opts in).
  * ``notify_failure_streak`` — extra fire when the consecutive-failure
    count equals this value (0 = disabled).
  * ``notify_failure_summary`` — when true, pipe the output tail through
    the local LLM hub (``src/clients/hub_endpoint.py``, ``claude-haiku-4-5``)
    for a one-line "what went wrong" summary prepended to the push body.
    Hub unreachable → silently falls back to the raw tail.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, List, NamedTuple, Optional, Protocol

import requests

from src import web_push
from src.chief.events.job_failed import publish_job_failed
from src.clients import hub_endpoint
from src.clients import llm as llm_client
from src.jobs.history.history import read_output_tail, read_run
from src.jobs.history.stats import consecutive_failed_runs
from src.jobs.run import pre_start
from src.jobs.run.adapter_job import job_runs_adapter
from src.jobs.run.outcome import OUTCOME_DEFERRED, OUTCOME_UNCONFIRMED, run_outcome
from src.jobs.run.run_status import RunStatus

logger = logging.getLogger(__name__)

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"

# Local LLM hub — see global CLAUDE.md "`local-llm-hub` local LLM hub".
# The model id lives once on :mod:`src.clients.llm`
# (:data:`llm_client.DEFAULT_MODEL`).
LOCAL_LLM_TIMEOUT_SECONDS = 8.0
SUMMARY_TAIL_CHARS = 500

_FAILURE_SUMMARY_SYSTEM_PROMPT = (
    "You are reviewing the tail of a failed job's stdout/stderr. Reply with "
    "ONE sentence (<= 25 words) describing the most likely root cause. No "
    "preamble."
)
_FAILURE_SUMMARY_MAX_TOKENS = 120


class JobNotifier(Protocol):
    """Minimal push-notification surface — see :class:`PushoverNotifier`.

    Named to say which channel family it belongs to: this
    module's own Jobs-tab failure-alert protocol, distinct from the
    vendored, domain-free :class:`src.notify.Notifier` (single method
    ``send_text``, no ``severity``) the login alert uses.
    """

    def notify(self, title: str, body: str, severity: str) -> None: ...


class NoopNotifier:
    """No-op notifier — used when credentials are not configured."""

    def notify(self, title: str, body: str, severity: str) -> None:
        return None


class PushoverNotifier:
    """POST to Pushover. Errors are logged and swallowed.

    ``severity`` maps to Pushover ``priority``:

    * ``"info"``    →  -1 (low/no sound)
    * ``"warning"`` →   0 (normal)
    * ``"error"``   →   1 (high — bypass quiet hours)
    """

    _PRIORITY = {"info": -1, "warning": 0, "error": 1}

    def __init__(
        self,
        api_token: str,
        user_key: str,
        *,
        http: Any = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self._api_token = api_token
        self._user_key = user_key
        self._http = http or requests
        self._timeout_seconds = timeout_seconds

    def notify(self, title: str, body: str, severity: str = "warning") -> None:
        # Pushover caps message length at ~1024 chars; truncate so the
        # tail of long failures doesn't get dropped by Pushover itself.
        max_message = 1024
        message = body if len(body) <= max_message else body[: max_message - 1] + "…"
        payload = {
            "token": self._api_token,
            "user": self._user_key,
            "title": title[:250],
            "message": message,
            "priority": self._PRIORITY.get(severity, 0),
        }
        try:
            resp = self._http.post(
                PUSHOVER_URL, data=payload, timeout=self._timeout_seconds
            )
            if not (200 <= resp.status_code < 300):
                logger.warning(
                    f"⚠️  pushover non-2xx: rc={resp.status_code} "
                    f"body={resp.text[:200]!r}"
                )
        except Exception as exc:  # noqa: BLE001 — exec-side: never raise
            logger.warning(f"⚠️  pushover send failed: {exc}")


def summarise_failure(
    tail: str, *, base_url: Optional[str] = None, model: str = ""
) -> Optional[str]:
    """Ask the local LLM hub for a one-line summary of ``tail``.

    Routes through the shared :func:`src.clients.llm.summarize` hub client
    instead of hand-rolling a second one — same OpenAI-shape
    ``/v1/chat/completions`` call, model constant, and ``LlmError`` handling
    as the Coding-tab read-aloud summary, just with a root-cause-focused
    system prompt, a short (executor-safe) timeout, and a capped reply.

    ``base_url`` is the saved hub base URL (``WebappConfig.llm_hub_url``); when
    empty the hub on this PC is detected. ``model`` is ``WebappConfig.llm_model``
    (empty: the hub client picks a served one).

    Returns ``None`` when no hub is found, it is unreachable or the response is
    malformed — the caller falls back to the raw tail. Bounded by a
    short timeout so a wedged hub can't stall the executor's exit.
    """
    snippet = tail[-SUMMARY_TAIL_CHARS:] if tail else ""
    if not snippet.strip():
        return None
    base = hub_endpoint.resolve(base_url or "").url
    if not base:
        return None
    try:
        summary = llm_client.summarize(
            base,
            snippet,
            system_prompt=_FAILURE_SUMMARY_SYSTEM_PROMPT,
            feature="failure-summary",
            model=model,
            max_tokens=_FAILURE_SUMMARY_MAX_TOKENS,
            timeout=LOCAL_LLM_TIMEOUT_SECONDS,
        )
    except llm_client.LlmError as exc:
        logger.debug(f"local LLM summary skipped: {exc}")
        return None
    return summary.splitlines()[0].strip() or None


def build_notifier_from_config(cfg: Any) -> JobNotifier:
    """Construct a JobNotifier from a :class:`WebappConfig`-shaped object.

    Returns :class:`NoopNotifier` when creds or the master switch are
    missing — every caller can unconditionally ``notifier.notify(...)``.
    """
    api_token = getattr(cfg, "pushover_api_token", "") or ""
    user_key = getattr(cfg, "pushover_user_key", "") or ""
    if not (api_token and user_key):
        return NoopNotifier()
    return PushoverNotifier(api_token, user_key)


def notify_failure(
    cfg: Any,
    job: Any,
    run_dir: Path,
    *,
    status: str,
    exit_code: Optional[int],
    reaped: bool = False,
    watchdog_note: Optional[str] = None,
    notifier: Optional[JobNotifier] = None,
) -> None:
    """Push failure notifications for a ``failed`` finalisation.

    Shared by the executor's normal finalise
    (:func:`app.cli.commands.run_job_cmd._finalize_run`) and the stranded-run
    reconciler (:func:`src.jobs.run.reap._reap_one`) — a run that
    fails because the launcher discovered a dead executor pages the same way
    a run that fails on its own exit code does.

    Three independent channels, all no-op on success:

    * Chief mailbox — one ``job-failed`` event for the fleet chief,
      gated by ``cfg.chief_job_failures``, a live chief and the canonical
      instance (:func:`src.chief.events.job_failed.publish_job_failed`).

    * Web push — each subscribed device's own switch (:func:`_push_to_devices`).

    * Pushover (global) — gated by ``cfg.notify_on_failure``,
      fires for every job.

    A Pushover notifier resolving to :class:`NoopNotifier` (no creds) is a
    silent no-op for that channel. The optional LLM summary (Pushover only) is
    best-effort; hub down → raw tail only. Any error inside this path is
    logged and swallowed — finalisation must keep going.

    ``exit_code`` is ``None`` for a reaped run — the dead executor never
    reported one — and renders as ``exit=unknown`` rather than a
    fabricated number; ``reaped=True`` appends a short note so the
    recipient knows this failure was discovered late, not live.

    ``watchdog_note`` is the executor's own
    :attr:`~app.cli.commands.run_job_supervision.RunWatchdog.note` — e.g.
    ``"watchdog: max runtime 33min exceeded"`` — passed through by the
    caller that already stamped it into the run record, rather than
    re-read from the just-written ``run.json`` here. A bare exit code
    from a watchdog kill is otherwise indistinguishable from the job's own
    failure and actively misleading (the process was healthy, just slow).
    Composes with ``reaped`` if a future caller ever has both.

    **Not every ``failed`` finalisation is reported as a failure.**
    Both channels consult :func:`src.jobs.run.outcome.run_outcome`: an exit
    code meaning "delivery was never established" pages as ``❓ … not
    confirmed`` at ``warning`` severity (Pushover priority 0 — no quiet-hour
    bypass) instead of ``❌ … failed`` at ``error``, and both bodies name the
    exit code's own meaning so the recipient need not open the log to learn
    that 124 is a stall. A run this launcher killed, reaped or watchdogged is
    a failure regardless of the code the torn-down tree reported. An exit code
    the job itself declares ``deferred`` sends nothing at all.

    A run that failed before it started (its record carries a
    :mod:`src.jobs.run.pre_start` reason class) has no exit code of its own: it
    renders ``exit=-`` with the class, and alerts once per failure streak.
    """
    try:
        if status != RunStatus.FAILED:
            return
        reason = pre_start.reason_of(read_run(run_dir))
        if reason is not None:
            _notify_pre_start(cfg, job, run_dir, reason, reaped, notifier)
            return
        wording = _failure_wording(job, run_dir, status, exit_code, reaped, watchdog_note)
        if wording is None:
            return

        # Independent of the push below: its own switch and its own swallow,
        # so neither a missing push credential nor a push error can keep the
        # chief from hearing about the run.
        publish_job_failed(
            cfg, job, run_dir,
            exit_code=exit_code,
            outcome="not-confirmed" if wording.unconfirmed else "failed",
        )
        _alert_owner(cfg, job, run_dir, wording, notifier)
    except Exception as exc:  # noqa: BLE001 — never block finalisation
        logger.warning(f"⚠️  notification path raised: {exc}")


def _notify_pre_start(
    cfg: Any, job: Any, run_dir: Path, reason: str, reaped: bool, notifier: Optional[JobNotifier],
) -> None:
    """Alert the chief and the owner of a run that never started, each once per streak."""
    told = pre_start.told_in_streak(job.id, run_dir.name)
    published = publish_job_failed(
        cfg, job, run_dir, exit_code=None, outcome=reason, already_told=told.chief,
    )
    # Before the sends: a channel that breaks must not turn every repeat into a new alert.
    pre_start.mark_told(
        run_dir, pre_start.Told(owner=True, chief=told.chief or published is not None)
    )
    late = " (reaped — end time not confirmed)" if reaped else ""
    wording = _FailureWording(
        unconfirmed=False, mark="❌", verdict="failed", severity="error", exit_text="-",
        detail=f"run={run_dir.name} exit=-{late} — did not start: {reason}",
    )
    if not told.owner:
        _alert_owner(cfg, job, run_dir, wording, notifier)
    elif cfg.notify_on_failure:
        _push_streak(cfg, job, run_dir, notifier or build_notifier_from_config(cfg), wording)


def _alert_owner(
    cfg: Any, job: Any, run_dir: Path, wording: "_FailureWording", notifier: Optional[JobNotifier],
) -> None:
    """The owner's own channels: web push and Pushover."""
    _push_to_devices(job, run_dir, wording)
    if cfg.notify_on_failure:
        _push_failure(cfg, job, run_dir, notifier or build_notifier_from_config(cfg), wording)


def _push_to_devices(job: Any, run_dir: Path, wording: "_FailureWording") -> None:
    """The Board app's web push: one per run, to each device with Job failed on,
    sent only by the canonical instance (:func:`src.web_push.notify`)."""
    web_push.notify(
        web_push.KIND_FAILED, f"job:{job.id}:{run_dir.name}",
        f"Board: {job.name} {wording.verdict}", wording.detail, "/?board=other",
    )


class _FailureWording(NamedTuple):
    """How one failed finalisation is worded on every channel."""

    unconfirmed: bool
    mark: str
    verdict: str
    severity: str
    exit_text: str
    detail: str     # "run=<id> exit=<code>" plus the origin and reason notes


def _failure_wording(
    job: Any, run_dir: Path, status: str, exit_code: Optional[int], reaped: bool,
    watchdog_note: Optional[str],
) -> Optional[_FailureWording]:
    """The alert wording for a ``failed`` run, or ``None`` when its job
    declared the exit code a deferral and nothing is sent."""
    exit_text = "unknown" if exit_code is None else str(exit_code)
    origin_note = " (reaped — end time not confirmed)" if reaped else ""
    if watchdog_note:
        origin_note += f" ({watchdog_note})"

    # A run this launcher itself ended or found dead is a failure whatever
    # exit code the torn-down tree reported; otherwise the scheduled-run
    # adapter's exit code decides whether this alert may use the word
    # "failed" at all. An unconfirmed run still pages —
    # nobody established that it delivered — but calling it a failure is
    # exactly what made these alerts stop being read.
    outcome, outcome_reason = run_outcome({
        "status": status,
        "exit_code": exit_code,
        "reaped": reaped,
        "watchdog": bool(watchdog_note),
    }, job.exit_outcomes, adapter_run=job_runs_adapter(job))
    if outcome == OUTCOME_DEFERRED:
        # The job declared this exit code a designed deferral: the
        # child chose not to do the work, and paging about it every night
        # is what trains a reader to ignore the real failures.
        logger.info(
            f"ℹ️ {job.id} run {run_dir.name} deferred (exit {exit_text}); "
            f"no failure alert"
        )
        return None
    unconfirmed = outcome == OUTCOME_UNCONFIRMED
    reason_note = f" — {outcome_reason}" if outcome_reason else ""
    return _FailureWording(
        unconfirmed=unconfirmed,
        mark="❓" if unconfirmed else "❌",
        verdict="not confirmed" if unconfirmed else "failed",
        severity="warning" if unconfirmed else "error",
        exit_text=exit_text,
        detail=f"run={run_dir.name} exit={exit_text}{origin_note}{reason_note}",
    )


def _push_failure(cfg: Any, job: Any, run_dir: Path, notifier: JobNotifier, wording: _FailureWording) -> None:
    """The Pushover failure alert, plus the streak alert when it is reached."""
    if isinstance(notifier, NoopNotifier):
        return
    tail = read_output_tail(run_dir, max_bytes=8 * 1024)
    body_parts: List[str] = []
    if cfg.notify_failure_summary:
        summary = summarise_failure(tail, base_url=cfg.llm_hub_url, model=cfg.llm_model)
        if summary:
            body_parts.append(summary)
    # The raw tail is what an operator wants when the summary is
    # missing or wrong — always include the last 500 chars.
    body_parts.append(tail[-500:] if tail else "(no output captured)")
    body_parts.append(f"— job={job.id} {wording.detail}")
    # The failed title is unchanged — "❌ <job>" already said it.
    # Only the new state needs the word, because ❓ alone is not
    # self-explanatory the way ❌ is.
    title = f"{wording.mark} {job.name}" + (
        f" — {wording.verdict}" if wording.unconfirmed else ""
    )
    notifier.notify(title, "\n\n".join(body_parts), severity=wording.severity)
    _push_streak(cfg, job, run_dir, notifier, wording)


def _push_streak(cfg: Any, job: Any, run_dir: Path, notifier: JobNotifier, wording: _FailureWording) -> None:
    """The one Pushover alert for reaching the configured failure count."""
    if isinstance(notifier, NoopNotifier):
        return
    streak = cfg.notify_failure_streak
    if streak and streak > 1:
        count = consecutive_failed_runs(job.id)
        if count == streak:
            notifier.notify(
                f"🔁 {job.name} — {count} consecutive failures",
                f"Failure streak reached {count} runs.\n"
                f"Most recent: {run_dir.name} (exit {wording.exit_text}).",
                severity="error",
            )
