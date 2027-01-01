"""Board tab — the fleet kanban's data plane.

    GET  /api/board                       → the five computed columns (token-gated)
    GET  /api/board/done?days_back=N      → issues closed on one earlier local day
                                            (token-gated)
    GET  /api/board/proof/{repo}/{pr}     → a merged UI PR's stored visual-proof report
                                            (Tailscale + passkey)
    GET  /api/board/chief-plan            → the chief's plan + answered marks (token-gated)
    POST /api/board/digest/read           → the morning digest card was read
                                            (board_owner.py; token-gated)
    POST /api/board/chief/answered        → record answered questions
                                            (Tailscale + passkey)
    POST /api/board/chief-plan/prune      → clear the plan's merged rows through
                                            fleet-config's writer (Tailscale + passkey)
    POST /api/board/questions/{id}/…      → Remove question and its Undo
                                            (board_questions.py; Tailscale + passkey)
    POST /api/board/github/refresh        → run the gh searches now, and start the
                                            owner-check list's and the CI sweep's
                                            refresh (token-gated)
    POST /api/board/answers               → store the answer sheet's answers, apply them
                                            after (board_owner.py; Tailscale + passkey)
    POST /api/board/issues/file           → file a GitHub issue, nothing spawned
                                            (token-gated)
    GET  /api/board/sessions/{sid}/exchange → last user↔assistant exchange
                                            (Tailscale + passkey — transcript text)
    POST /api/board/issues/start          → spawn /issue-start|yolo <N> in the
                                            issue's repo (Tailscale + passkey)

Split into modules by concern, like ``jobs.py`` and ``sessions.py``: the
fleet-chief lifecycle and its settings routes (``/api/board/chief/*``) live in
:mod:`app.webapp.routers.board.board_chief`, mounted here via ``include_router`` so
``app/webapp/server.py`` still registers one ``board.router``. The spawn-then-
type mechanics both route modules share (readiness, quiescence, framing, the
per-launch model selector) live in :mod:`app.webapp.routers.board.board_spawn`, which
neither imports the other through.

``GET /api/board`` is the 5s poll target, so it does only cheap work: the live
session list from the session-host, one state-file read, one jobs-runs walk
(all in worker threads, gathered concurrently) and a pure memory read of the
GitLab cache. The ``glab`` subprocesses run in a background refresh: the ↻ tap's
POST, or, when a visible Board tab's poll carries the view header, the one
server-wide refresh :mod:`src.board.view_refresh` starts once per TTL however
many tabs are open. Column assembly is pure logic in :mod:`src.board`.

The board + refresh routes are read-only repo/session metadata — the same gate
class as ``GET /api/claude-code/sessions`` (bearer token, no passkey). The
drill-down exchange and issue-start routes are terminal-grade and get
the passkey gate in ``middleware._terminal_guard_level``; the reply proxy
lives beside its session siblings in ``routers/sessions.py``.

Issue-start is injection-safe by construction: the first prompt (``-i``) is built
**server-side** as ``/issue-<mode> <N>`` with ``mode`` allowlisted and ``N``
int-validated, so the string that reaches the session-host's unquoted
``cmd /c`` line can never contain a metacharacter. An optional dispatch brief
keeps that property: its text goes to a launcher-owned file and only
the uuid-named path rides the prompt as ``--brief <path>``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from app.webapp import chief_doorbell, supervisor
from app.webapp.hot_poll import FRESH_DEADLINE_S, BuildSteps, hot_poll, session_poll
from app.webapp.route_pools import BOARD_FILES, OUTBOUND, SESSION_HOST, run_on
from app.webapp.routers._helpers import (
    attach_provider_web_urls,
    audit_session_start_and_maybe_mirror,
    maybe_json,
    safe_int,
    spawn_launcher_session,
)
from app.webapp.routers.board import (
    board_chief,
    board_lane,
    board_owner,
    board_playbooks,
    board_questions,
)
from app.webapp.routers.board.board_spawn import (
    SESSION_HOST_UNREACHABLE,
    _resolve_repo_entry,
    applied_context,
    applied_effort,
    dispatch_context,
    dispatch_effort,
    read_live_sessions,
)
from app.webapp.routers.machine import worktrees
from src import agents, audit, board
from src.board import morning_digest, view_refresh
from src.board.cards import answer_landed, backlog_buckets, card_summary, lane_steer
from src.board.cards.exchange import resolve_exchange, unavailable
from src.board.live import active_issue_claims
from src.board.owner import owner_checks
from src.board.proof import proof_judge, proof_reports
from src.chief.lanes import dispatch_brief, skills_preflight
from src.chief.planning import answers as chief_answers
from src.chief.planning import plan as chief_plan
from src.chief.planning import plan_prune
from src.clients import gitlab as forge
from src.clients import session as session_client
from src.jobs.history import snapshot as jobs_snapshot
from src.launching.flags import (
    build_copilot_flags,
    copilot_prompt_flag,
    unknown_model_detail,
)
from src.launching.launcher import open_local_terminal_window, spawn_claude_session
from src.safe_files.safe_redact import redact
from src.session_view.files.outbox import HTML_CSP, HTML_MEDIA
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()
router.include_router(board_chief.router)
router.include_router(board_owner.router)
router.include_router(board_lane.router)
router.include_router(board_playbooks.router)
router.include_router(board_questions.router)
router.include_router(worktrees.router)


def _github_section(snap: Dict[str, Any]) -> Dict[str, Any]:
    """``available`` says whether the GitHub-sourced columns are real.

    ``False`` means the cache has never been filled in this process (a
    webapp restart empties it), so an empty Backlog/Done is *unknown*, not
    zero — the same ``available`` contract as ``sessions_state`` and
    ``active_issues``. ``error`` is orthogonal: set with ``available: True``
    it means the last refresh failed and the lists are the older good data.
    """
    fetched_at = snap.get("fetched_at")
    return {
        "available": fetched_at is not None,
        "fetched_at": fetched_at,
        "error": snap.get("error"),
        # The open-issue search filled GitHub's 1000-result ceiling, so the
        # Backlog may be missing issues: said on the Board, never hidden.
        "truncated": bool(snap.get("truncated")),
    }


def _mark_active_backlog(
    columns: Dict[str, List[Dict[str, Any]]],
    active_rows: Dict[str, Any],
    claim_states: Dict[str, str],
) -> None:
    """Annotate each backlog card from the shared ``repo#number`` mapping.

    ``claim_state`` is ``None`` (no claim) or the row owner's ``live`` /
    ``dead`` / ``unknown`` verdict. A ``dead`` claim is a lane that
    is provably gone, so the card is not ``in_progress``; ``unknown`` (an
    owner-less row, or liveness that could not be read) stays
    ``in_progress`` and the UI flags it unverified.
    """
    active_keys = {str(key).lower(): key for key in active_rows}
    for card in columns.get("backlog", []):
        repo = str(card.get("repo") or "").strip().lower()
        number = card.get("number")
        key = f"{repo}#{number}" if repo and isinstance(number, int) else ""
        row_key = active_keys.get(key)
        state = (
            claim_states.get(row_key, active_issue_claims.CLAIM_UNKNOWN)
            if row_key is not None
            else None
        )
        card["claim_state"] = state
        card["in_progress"] = state in (
            active_issue_claims.CLAIM_LIVE, active_issue_claims.CLAIM_UNKNOWN
        )


@router.get("/api/board")
async def get_board(request: Request, fresh: bool = False) -> Dict[str, Any]:
    """The five columns + source health, cheap enough for the 5s poll.

    Built through :class:`app.webapp.hot_poll.HotPoll`: ``stale``
    is ``true`` when the build ran past its deadline and this is the last
    good board, ``age_seconds`` old (``generated_at`` says when it was built).
    ``fresh=1`` waits up to :data:`app.webapp.hot_poll.FRESH_DEADLINE_S` for
    a build started after the request, for a caller about to start a lane.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    if request.headers.get(view_refresh.VIEW_HEADER) == "1":
        view_refresh.on_view(request.app.state, cfg)
    poll = hot_poll(request.app.state, "GET /api/board")
    payload = await poll.get(
        functools.partial(_build_board_payload, cfg), deadline_s=FRESH_DEADLINE_S if fresh else None
    )
    # fleet_root: what Copy puts in place of an owner step's ``<root>``; null is unknown.
    return supervisor.with_parts(payload, request.app.state, fleet_root=owner_checks.fleet_root(cfg.projects_dir))


# How far back "Show earlier" reaches: a week of catching up, one ``gh`` search per day.
_DONE_DAYS_BACK_MAX = 7


@router.get("/api/board/done")
async def get_board_done(request: Request, days_back: int = 1) -> Dict[str, Any]:
    """Issues closed on one earlier local day, for the Done lane's "Show earlier".

    ``days_back=1`` is yesterday on this host's clock, a local calendar day (see
    :func:`forge.local_day_window`). One ``glab`` read per tap, never on the
    5 s poll; the day's stored proofs then go to the proof judge.
    """
    if not 1 <= days_back <= _DONE_DAYS_BACK_MAX:
        raise HTTPException(
            status_code=400,
            detail=f"days_back must be between 1 and {_DONE_DAYS_BACK_MAX}",
        )
    cfg: WebappConfig = request.app.state.webapp_config
    if not cfg.gitlab_group.strip():
        raise HTTPException(status_code=409, detail="set gitlab_group in Settings")
    day = date.today() - timedelta(days=days_back)
    try:
        items = await run_on(
            OUTBOUND, forge.search_done_on, cfg.gitlab_group, day, host=cfg.gitlab_host)
    except forge.GlabError as exc:
        logger.warning(f"⚠️ glab done read for {day.isoformat()} failed: {exc}")
        raise HTTPException(status_code=502, detail=f"glab could not read that day: {redact(exc)}")
    items = await run_on(BOARD_FILES, proof_judge.annotate, items, cfg.projects_dir)
    proof_judge.start(cfg, items)
    return {"days_back": days_back, "day": day.isoformat(), "items": items}


@router.get("/api/board/proof/{repo}/{pr}")
async def get_board_proof(request: Request, repo: str, pr: int) -> Response:
    """One merged UI PR's visual-proof report, read from the repo's .proof folder.

    Screenshots of the real app, so it is terminal-grade content behind the
    Tailscale + passkey gate (``middleware._TERMINAL_GUARD_RULES``) and never
    leaves this machine. The HTML is self-contained; it is served under the
    scriptless CSP the outbox uses, so opening it directly runs nothing. The
    store is read-only here. A missing report is a 404, whatever the reason.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    path = await run_on(BOARD_FILES, proof_reports.report_path, repo, pr, cfg.projects_dir)
    if path is None:
        raise HTTPException(status_code=404, detail="no proof report for that PR")
    try:
        body = await run_on(BOARD_FILES, path.read_bytes)
    except OSError as exc:
        logger.warning("⚠️ proof report %s#%s unreadable: %s", repo, pr, exc)
        raise HTTPException(status_code=404, detail="no proof report for that PR")
    return Response(
        content=body,
        media_type=HTML_MEDIA,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": HTML_CSP,
        },
    )


def _annotate_summaries(
    cards: List[Dict[str, Any]], state: Dict[str, Any], active_issues: Dict[str, Any], github: Dict[str, Any],
) -> None:
    """Each worker card's summary; the standing chief shows "standing by", so it gets none.

    Cached per change of each event log, so an idle poll reads no transcript.
    """
    workers = [c for c in cards if not board._is_chief_card(c)]
    card_summary.annotate(workers, state["rows"], active_issues["rows"], github.get("prs") or [])


async def _build_board_payload(cfg: WebappConfig, steps: BuildSteps) -> Dict[str, Any]:
    active_issues_file = Path(cfg.sessions_state_file).with_name("active-issues.json")
    # No quota here: both tabs' usage meters read ``/api/rate-limits``,
    # one endpoint, so the two can never show different readings.
    live_read, state, active_issues, job_cards = await asyncio.gather(
        steps.run("read_live_sessions", read_live_sessions, cfg.session_host_port),
        steps.run("read_sessions_state", board.read_sessions_state, Path(cfg.sessions_state_file)),
        steps.run("read_active_issues", board.read_active_issues, active_issues_file),
        steps.run("jobs_attention", board.jobs_attention),
    )
    github = forge.snapshot()
    live, live_error = live_read
    # The sent answers' rows, from their file, so every device shows the same;
    # an unconfirmed chief message the chief's log now shows turns done here.
    sent_answers = await steps.run(
        "read_answer_jobs", answer_landed.refresh, live if live_error is None else None)

    live = board_chief._reconcile_chief_labels(
        live, state["rows"], cfg.fleet_config_dir
    )
    # Claim owner liveness: an unreadable session list is None, so the
    # contract answers unknown rather than calling every owner dead.
    claim_states = await steps.run(
        "classify_claims",
        active_issue_claims.classify_claims,
        active_issues["rows"],
        live_session_ids=(
            board._live_launcher_session_ids(live) if live_error is None else None
        ),
        fleet_config_dir=Path(cfg.fleet_config_dir),
    )
    # Per-card transcript reads — unbounded in session count and re-run every
    # 5s while the Board is open, so it goes off the loop like the five
    # inputs above.
    chief_unread = await steps.run("chief_mailbox_unread", chief_doorbell.unread_mailbox_age, cfg)
    session_cards = await steps.run(
        "merge_sessions",
        board.overlaid_cards,
        live, state["rows"], active_issues["rows"], claim_states,
        chief_unread_seconds=chief_unread,
    )
    held = chief_doorbell.held_ring(cfg)
    for card in session_cards:
        if board._is_chief_card(card):
            card["doorbell_held"] = held
    # A session opened from a Board card copies the same link as one opened
    # from the Coding tab, which reads ``web_url``. Same bounded reads, off
    # the loop and cached, so the Board poll re-uses whatever the
    # (identically-paced) sessions poll found.
    await steps.run("attach_provider_web_urls", attach_provider_web_urls, session_cards, cfg)
    # The drawer's steer row: what each card offers and where a sent Pause stands.
    managed = await steps.run("read_chief_managed", board_lane.managed_lanes, Path(cfg.chief_managed_file))
    await steps.run("annotate_lane_steer", lane_steer.annotate_board, session_cards, managed, state["rows"])
    await steps.run("annotate_card_summary", _annotate_summaries, session_cards, state, active_issues, github)
    columns = board.build_board(session_cards, github, job_cards)
    columns["done"] = await steps.run(
        "annotate_proof", proof_judge.annotate, columns["done"], cfg.projects_dir)
    _mark_active_backlog(columns, active_issues["rows"], claim_states)
    bucket_sources = await steps.run(
        "read_plan_index", _read_bucket_sources,
        Path(cfg.chief_plan_file), active_issues_file,
        forge.membership(cfg.gitlab_group, cfg.gitlab_host))
    buckets, owner_section = _place_backlog(
        columns, github, bucket_sources, active_issues["available"])
    digest = await steps.run(
        "morning_digest", functools.partial(
            morning_digest.build, Path(cfg.chief_plan_file), columns["other"],
            cfg.gitlab_group, gitlab_host=cfg.gitlab_host))

    return {
        "generated_at": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "columns": columns,
        "github": _github_section(github),
        **_source_sections(live_error, state, active_issues),
        **_jobs_snapshot_fields(),
        # Where each backlog issue stands: the per-bucket counts every card
        # reads, and the sources the buckets could not read, so the client
        # says "unknown" instead of "Not planned".
        "backlog_buckets": buckets,
        # Issues waiting on the owner (owner_check labels), from their own
        # cache: ``available: false`` until a list has landed, never "none".
        # Each item carries its backlog ``bucket`` and whether it is ``counted``.
        "owner_checks": owner_section,
        "answer_jobs": sent_answers,
        # The morning digest card's gate and what only the server can list.
        "digest": digest,
    }


def _source_sections(
    live_error: Optional[str], state: Dict[str, Any], active_issues: Dict[str, Any],
) -> Dict[str, Any]:
    """Whether each card source could be read, and how fresh it is.

    ``live_sessions.available: false`` means the session-host could not be
    read, so Claude's turn and Your turn are unknown, not empty: the same
    contract as ``github.available``.
    """
    return {
        "live_sessions": {"available": live_error is None, "error": live_error},
        "sessions_state": {
            "available": state["available"], "stale": state["stale"], "updated_at": state["updated_at"],
        },
        "active_issues": {
            "available": active_issues["available"],
            "updated_at": active_issues["updated_at"],
            "count": len(active_issues["rows"]),
        },
    }


def _jobs_snapshot_fields() -> Dict[str, Any]:
    """The Board's reads of the jobs runtime snapshot the job cards came from.

    ``jobs_snapshot`` is its age, so a stale one can never pass for current.
    ``running_jobs`` is the running job ids from that same snapshot, ``null``
    when unknown: the chief's ``board`` digest reads them here instead of
    ``/api/jobs``, whose per-job schtasks reads cost seconds on a slow machine.
    """
    return {
        "jobs_snapshot": jobs_snapshot.latest_description(),
        "running_jobs": jobs_snapshot.latest_running_ids(),
    }


def _place_backlog(
    columns: Dict[str, Any],
    github: Dict[str, Any],
    sources: Tuple[Dict[str, Any], bool],
    markers_available: bool,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Put every open issue in one bucket; return that section and the owner checks.

    The records join the Backlog list here. Your turn's owner count reads the
    same partition: an open owner check counts only while its issue sits in
    Waiting on you. Before the first GitHub fetch there is no partition, so
    the owner items keep the plain unmarked rule.
    """
    plan_index, markers_missing = sources
    records = [dict(row) for row in github.get("records") or []]
    buckets = backlog_buckets.classify(
        columns["backlog"], records, plan_index,
        markers_read=markers_available or markers_missing,
        # Lite has no dormant-repo switch, so none is dormant: a known answer.
        dormant_repos=set(),
    )
    columns["backlog"] = columns["backlog"] + records
    owner_section = owner_checks.snapshot()
    if github.get("fetched_at") is not None:
        buckets["your_turn"] = backlog_buckets.owner_counts(
            columns["backlog"], owner_section["items"], plan_index)
        if owner_section["available"]:
            owner_checks.set_uncounted(
                item["ref"] for item in owner_section["items"]
                if not item["counted"] and not item.get("mark"))
    return buckets, owner_section


def _read_bucket_sources(
    plan_file: Path, markers_file: Path, member_of: chief_plan.Membership,
) -> Tuple[Dict[str, Any], bool]:
    """The plan index and whether the marker file is simply absent.

    An absent marker file means no issue is claimed, a known answer; a file
    that is there but unreadable leaves every claim unknown.
    """
    return chief_plan.read_plan_index(plan_file, member_of), not markers_file.exists()


@router.get("/api/board/chief-plan")
async def get_chief_plan(request: Request) -> Dict[str, Any]:
    """The chief's plan for the Board's "Chief's plan" card.

    Read-only, polled alongside ``/api/board``: ``state`` is ``ok`` (with
    ``updated_at``, ``lanes``, ``queue``, ``waiting_on_owner``), ``empty``
    or ``unreadable``. Whether the chief is running is the client's to say,
    from the session cards ``/api/board`` already carries.

    An ``ok`` plan also carries ``answered``: the keys of the
    questions any device already answered on this version of the plan, so
    every device marks them alike.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(BOARD_FILES, _read_plan_with_answers, cfg)


def _read_plan_with_answers(cfg: WebappConfig) -> Dict[str, Any]:
    return chief_answers.read_plan_with_answers(
        Path(cfg.chief_plan_file), cfg.gitlab_group, cfg.gitlab_host
    )


@router.post("/api/board/chief-plan/prune")
async def post_chief_plan_prune(request: Request) -> Dict[str, Any]:
    """Clear every ``merged`` row from the chief's plan (Tailscale + passkey).

    The edit is the Copilot folder's own plan writer; the app never writes the file.
    ``{"pruned": n}`` on success. 503 when that folder cannot serve the verb
    (the plan file is untouched), 409 when the writer refuses the plan on disk.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        pruned = await run_on(OUTBOUND,
            plan_prune.prune_merged, cfg.fleet_config_dir, cfg.chief_plan_file
        )
    except plan_prune.PlanPruneUnavailable as exc:
        raise HTTPException(status_code=503, detail=redact(exc))
    except plan_prune.PlanPruneRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"pruned": pruned}


@router.post("/api/board/chief/answered")
async def post_chief_answered(request: Request) -> Dict[str, Any]:
    """Record the questions the answer sheet just sent (Tailscale +
    passkey, as every ``/api/board/chief/`` route).

    Body: ``{"updated_at": <the plan version answered>, "ids": [<key>]}``.
    Recorded only while that is still the plan on disk; a plan the chief has
    since rewritten has no use for the marks, so ``recorded`` is ``false``
    and nothing is written. Either way the reply carries the current plan's
    ``updated_at`` and ``answered`` keys. Never touches the plan file.
    """
    body = await maybe_json(request)
    updated_at = body.get("updated_at")
    ids = chief_answers.clean_ids(body.get("ids"))
    if not isinstance(updated_at, str) or ids is None:
        raise HTTPException(
            status_code=400, detail="updated_at must be a string and ids a list of strings"
        )
    cfg: WebappConfig = request.app.state.webapp_config
    plan = await run_on(BOARD_FILES, _read_plan_with_answers, cfg)
    if plan["state"] != "ok":
        return {"recorded": False, "updated_at": "", "answered": []}
    if plan["updated_at"] != updated_at:
        return {"recorded": False, "updated_at": plan["updated_at"], "answered": plan["answered"]}
    try:
        answered = await run_on(BOARD_FILES, chief_answers.record_answered, updated_at, ids)
    except OSError as exc:
        logger.warning("⚠️ chief answered marks not written: %s", exc)
        raise HTTPException(status_code=500, detail="answered marks not written")
    return {"recorded": True, "updated_at": updated_at, "answered": answered}


@router.post("/api/board/github/refresh")
async def refresh_github(request: Request) -> Dict[str, Any]:
    """Run the group-wide GitLab reads now: the ↻ tap, which always runs.

    The route keeps the full app's path so the Board's client is shared. The
    owner-check list refreshes beside it in a background thread, and the proof
    judge starts after the reads for today's Done, so the ↻ never waits on
    either; the poll shows them landing. The open Board's own refresh is
    server-side, started from its poll (see :func:`get_board`).
    """
    cfg: WebappConfig = request.app.state.webapp_config
    view_refresh.start_side_sweeps(cfg)
    snap = await run_on(OUTBOUND, forge.refresh, cfg.gitlab_group, cfg.gitlab_host)
    proof_judge.start(cfg, snap.get("done") or [])
    return _github_section(snap)


# GitLab's own title limit is 255; the body cap keeps a filed issue a work
# request, well under GitLab's description limit, rather than a document dump.
_FILE_TITLE_MAX = 255
_FILE_BODY_MAX = 20_000


@router.post("/api/board/issues/file")
async def file_issue(request: Request) -> Dict[str, Any]:
    """File a GitLab issue for the chief to triage, without spawning anything.

    Body: ``{"repo": str, "title": str, "body": str, "proof"?: {"pr": int,
    "issue": int}}``. The repo must be one in the projects folder, the same
    lookup ``issues/start`` uses.

    ``proof`` names the Done row whose doubt this fix answers: see
    :func:`board_owner.proof_source` and :func:`board_owner.answer_doubt_with_fix`.
    A failed filing changes nothing, so the doubt stays open.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    title = str(body.get("title") or "").strip()
    text = str(body.get("body") or "").strip()
    proof = board_owner.proof_source(body.get("proof"))
    title_max = board_owner.FIX_TITLE_MAX if proof else _FILE_TITLE_MAX
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    if len(title) > title_max:
        raise HTTPException(status_code=400, detail=f"title is over {title_max} characters")
    if len(text) > _FILE_BODY_MAX:
        raise HTTPException(status_code=400, detail=f"body is over {_FILE_BODY_MAX} characters")
    entry = _resolve_repo_entry(cfg, str(body.get("repo") or "").strip())
    try:
        url = await run_on(
            OUTBOUND, forge.create_issue, cfg.gitlab_group, entry.name, title, text, cfg.gitlab_host,
            board_owner.FIX_LABELS if proof else (),
        )
    except forge.GlabError as exc:
        logger.warning(f"⚠️ filing an issue on {entry.name} failed: {exc}")
        raise HTTPException(status_code=502, detail=f"glab could not file the issue: {redact(exc)}")
    logger.info(f"✅ issue filed on {entry.name}: {url}")
    if not proof:
        return {"repo": entry.name, "url": url}
    answered = await run_on(
        BOARD_FILES, board_owner.answer_doubt_with_fix, cfg, entry.name, proof, url, title)
    return {"repo": entry.name, "url": url, **answered}


@router.get("/api/board/sessions/{sid}/exchange")
async def session_exchange(sid: str, request: Request) -> Dict[str, Any]:
    """Last user↔assistant exchange for a live session (Tailscale + passkey).

    Structured history wins when it correlates safely (a Copilot session's
    ``events.jsonl`` reports ``native``). An unsupported agent, or a session
    whose history cannot be read, falls back to the launcher's exact-id PTY
    capture + input audit, parsed on demand (never on the Board poll).
    Distinct unavailable reasons let the client separate true-empty from
    source error.

    Built through a per-session :class:`app.webapp.hot_poll.HotPoll`:
    past its deadline the answer is the last good one, with
    ``stale: true`` and ``age_seconds``.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    poll = session_poll(request.app.state, "GET exchange", sid)
    return await poll.get(functools.partial(_build_exchange, cfg, sid))


async def _build_exchange(cfg: WebappConfig, sid: str, steps: BuildSteps) -> Dict[str, Any]:
    (live, host_error), state = await asyncio.gather(
        steps.run("read_live_sessions", read_live_sessions, cfg.session_host_port),
        steps.run("read_sessions_state", board.read_sessions_state, Path(cfg.sessions_state_file)),
    )
    session = next(
        (item for item in live if str(item.get("session_id")) == str(sid)), None
    )
    if session is None:
        # An unreadable session list is not "the session ended": the
        # session may be alive behind a session-host that timed out once.
        return unavailable(
            SESSION_HOST_UNREACHABLE if host_error else "session_not_found"
        )
    row = board.state_row_for_session(live, state["rows"], sid)
    transcript = (row or {}).get("transcript_path")
    result = await steps.run(
        "resolve_exchange",
        resolve_exchange,
        session,
        transcript,
        audit.transcript_path(sid),
        audit.session_log_path(sid),
    )
    if result.get("source") == "launcher":
        logger.info(
            "ℹ️ Board exchange %s (%s) used exact-id launcher capture; "
            "native transcript unavailable",
            sid[:8], session.get("agent") or "copilot",
        )
    elif not result.get("available"):
        logger.info(
            "ℹ️ Board exchange %s (%s) unavailable: %s",
            sid[:8], session.get("agent") or "copilot", result.get("reason"),
        )
    return result


def _opens_pc_window(chief_dispatch: bool, body: Dict[str, Any]) -> bool:
    """Whether a Board launch may open the PC mirror window.

    The fleet chief dispatches over loopback with no browser flag, and its
    workers run unwatched: a window per dispatch put its whole queue on
    the owner's desktop. Such a launch opens none; the window comes when they
    open the session by hand (the Code tab's row, or the mirror action).
    A browser's own Board tap (``desktop`` or ``in_page`` set) keeps the
    usual rule, chief running or not.
    """
    return not chief_dispatch or bool(body.get("desktop")) or bool(body.get("in_page"))


def _dispatch_session_name(repo: str, number: int, title: str) -> str:
    """``<repo>#<N> <issue title>`` for a chief-dispatched session.

    ``title`` is the request's own when it carries one, else the Board's
    cached GitLab issue (a pure memory read). Neither known -> ``<repo>#<N>``
    alone, never a guess. The session-host caps a manual title at its own
    length limit, after the ``<repo>#<N>`` prefix that identifies the work.
    """
    if not title:
        title = next(
            (
                str(row.get("title") or "").strip()
                for row in forge.snapshot().get("issues") or []
                if row.get("number") == number
                and str(row.get("repo") or "").lower() == repo.lower()
            ),
            "",
        )
    return f"{repo}#{number} {title}".strip()


@router.post("/api/board/issues/start")
async def start_issue(request: Request) -> Dict[str, Any]:
    """One-tap ▶ Start / ⚡ YOLO on a backlog card (Tailscale + passkey).

    Body: ``{"repo": str, "number": int, "mode": "start"|"yolo",
    "model": str, "rows": int, "cols": int, "title": str}``. The repo must
    resolve to a directory in the projects folder (the same live listing the
    Coding tab launches from); the prompt is built here as
    ``/issue-<mode> <number>`` — client text never reaches the command line.
    Spawns a streamed PTY session exactly like a Coding-tab launch (PC
    mirror rules included); the `/issue-*` skills themselves handle branch +
    worktree claiming inside the session.

    ``model`` is the dispatch bar's provider-qualified selector
    applied to one-tap starts. Absent (stale-cache
    client) → the persisted Coding model.

    The optional ``title`` (the Board card's issue title) auto-names the
    session after the issue via the manual-override path, so it is
    recognizable in the Coding tab without waiting for the agent to self-name.
    The title is display data — it never reaches the command line.

    The optional ``brief`` is a dispatcher's scope,
    queue and constraints for the lane, carried on the one channel the lane
    trusts — its launch command. The text is written to a launcher-owned file
    (:mod:`src.chief.lanes.dispatch_brief`) and only that uuid-named path is appended as
    ``--brief <path>``, so the invariant above still holds. Absent (or
    ``null``) → the prompt is byte-identical to a brief-less start; empty or
    oversize → 400.
    A ``playbook`` id pre-fills the brief from that playbook
    (:mod:`src.chief.lanes.playbooks`); a ``brief`` beside it is the owner's edit and wins.

    The optional ``effort`` overrides the saved per-model effort for this
    launch (:func:`_launch_flags`); the response echoes it only when applied.
    The optional ``context`` (``default`` | ``long_context``) does the same for
    the saved context tier; any other value is a 400 and nothing is spawned.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    repo = str(body.get("repo") or "").strip()
    mode = str(body.get("mode") or "start").strip().lower()
    if mode not in ("start", "yolo"):
        raise HTTPException(status_code=400, detail=f"unknown mode: {mode}")
    number = _issue_number(body)
    rows = safe_int(body, "rows", 40)
    cols = safe_int(body, "cols", 120)
    title = str(body.get("title") or "").strip()
    model = str(body.get("model") or "").strip().lower()
    brief, playbook_id = await board_playbooks.resolve_brief(body)
    entry = await _launchable_entry(cfg, repo, number)
    agent, base_flags, effort, context = _launch_flags(cfg, body, model)

    prompt = f"/issue-{mode} {number}"
    brief_path = None
    if brief is not None:
        brief_path = await run_on(BOARD_FILES, dispatch_brief.write_brief, brief)
        prompt = f"{prompt} --brief {brief_path.as_posix()}"
    native_name_flags = agents.native_session_name_flags_for(agent, title)
    flags = " ".join(
        part
        for part in (base_flags, native_name_flags, copilot_prompt_flag(prompt))
        if part
    )
    try:
        session, sid = await spawn_launcher_session(
            spawn_claude_session, cfg,
            project_dir=Path(entry.project_dir), name=entry.name,
            flags=flags, agent=agent, rows=rows, cols=cols,
        )
    except Exception:
        # No lane will ever read it — don't leave it for the TTL sweep.
        if brief_path is not None:
            await run_on(BOARD_FILES, dispatch_brief.discard_brief, brief_path)
        raise
    if brief is not None:
        await run_on(BOARD_FILES, board_playbooks.remember_brief, entry.name, number, brief, playbook_id)
    chief_dispatch = await board_chief._mark_chief_managed(
        cfg, request, sid, entry.name, number)
    await audit_session_start_and_maybe_mirror(
        cfg, request, body,
        sid=sid, agent=agent, name=entry.name, project=entry.project_dir,
        skill=prompt, audit_mod=audit, mirror_fn=open_local_terminal_window,
        brief_chars=len(brief) if brief is not None else None,
        mirror=_opens_pc_window(chief_dispatch, body),
    )
    await _name_launched_session(cfg, sid, entry.name, number, title, chief_dispatch)
    return {"launched": prompt, "repo": entry.name, "session": session,
            **_applied_overrides(agent, base_flags, effort, context)}


async def _name_launched_session(
    cfg: WebappConfig, sid: Optional[str], repo_name: str, number: int, title: str,
    chief_dispatch: bool,
) -> None:
    # Auto-name the session after the issue title: a Board-started
    # session is then recognizable in the Coding tab immediately, instead of
    # inheriting the first-prompt/OSC-derived default. Reuses the manual
    # override (a launcher-side ``manual_title`` set, wins over the agent's
    # later self-naming). Best-effort — a rename failure must never fail an
    # otherwise-successful launch. No readiness wait needed: the rename is a
    # pure in-memory attribute set on the session record, never typed into
    # the PTY (the racy agent-native injection was since removed). Agents
    # with a verified spawn-time --name flag also receive the same safe title
    # above, so their native resume picker is synchronized from birth.
    # A chief dispatch types only the launch command, so the first-prompt
    # capture would name the lane after that command and its brief path.
    # It is named `<repo>#<N> <issue title>` instead, through the same
    # rename; the host keeps `manual_title` apart from the captured prompt
    # title, so the name survives the capture. Manual starts keep `title`.
    name = _dispatch_session_name(repo_name, number, title) if chief_dispatch else title
    if sid and name:
        await _auto_name_session(cfg, sid, name)


def _applied_overrides(
    agent: str, flags: str, effort: Optional[str], context: Optional[str]
) -> Dict[str, str]:
    """The per-launch overrides that reached ``flags``, keyed by body field."""
    applied = {
        "effort": applied_effort(agent, flags, effort),
        "context": applied_context(agent, flags, context),
    }
    return {key: value for key, value in applied.items() if value}


def _launch_flags(
    cfg: WebappConfig, body: Dict[str, Any], model: str
) -> Tuple[str, str, Optional[str], Optional[str]]:
    """``(agent, flags, effort, context)`` for an issue start, always on Copilot.

    ``model`` is the dispatch bar's selector (``copilot:<id>`` or a bare id);
    empty keeps the saved Copilot model. An id outside ``copilot_models`` is
    a 400. ``effort`` and ``context`` are the body's per-launch overrides of
    the saved ones: a value Copilot does not accept is a 400, and ``None``
    keeps the saved one.
    """
    model_id = model.split(":", 1)[1] if model.startswith("copilot:") else model
    if model_id and model_id not in ("default", *cfg.copilot_models):
        raise HTTPException(status_code=400, detail=unknown_model_detail(model))
    effort = dispatch_effort(_requested_text(body, "effort"))
    context = dispatch_context(_requested_text(body, "context"))
    flags = build_copilot_flags(
        cfg, model_override=model_id or None, effort_override=effort,
        context_override=context)
    return "copilot", flags, effort, context


def _requested_text(body: Dict[str, Any], key: str) -> Optional[str]:
    """The body's per-launch ``key``, ``None`` when absent; 400 when not a string."""
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{key} must be a string")
    return value.strip().lower()


async def _launchable_entry(cfg: WebappConfig, repo: str, number: int) -> Any:
    """The repo's project entry once all four issue skills are found; 409 naming any that is not.

    A lane that cannot run its /issue-* skill only stalls, so it is never spawned."""
    entry = _resolve_repo_entry(cfg, repo)
    refusal = skills_preflight.refusal(await run_on(BOARD_FILES,
        skills_preflight.check_skills, cfg.skills_dir, cfg.fleet_config_dir))
    if refusal:
        logger.warning("⚠️ issue start refused for %s#%s: %s", repo, number, refusal)
        raise HTTPException(status_code=409, detail=refusal)
    return entry


def _issue_number(body: Dict[str, Any]) -> int:
    """The body's positive issue ``number``; 400 otherwise."""
    try:
        number = int(body.get("number"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="number must be an integer")
    if number <= 0:
        raise HTTPException(status_code=400, detail="number must be positive")
    return number


async def _auto_name_session(cfg: WebappConfig, sid: str, name: str) -> None:
    """Rename a just-started session; a failure is logged, never raised."""
    try:
        await run_on(SESSION_HOST,
            session_client.rename, cfg.session_host_port, sid, name
        )
    except session_client.SessionHostError as exc:
        logger.warning(
            "⚠️ Board issue-start could not auto-name session %s: %s",
            sid[:8], exc,
        )
