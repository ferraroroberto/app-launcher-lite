"""Session-claim/merge logic for the Board tab (split out of ``board.py``).

Joins the **live session list** from the session-host
(``session_client.list_sessions``) with the hook-written state rows
(:mod:`src.board.live.state`) into board cards. The join is exact launcher id +
agent when a writer supplies those fields; rows without a launcher id fall back
to an agent-gated normalized-cwd claim. Two such live sessions in one directory
tie-break by most recent ``started_at``; the rest show ``unknown``.

Shared session title: the state row also carries ``name``/``name_source``
(the live Claude Code session title). :func:`merge_sessions`
copies those onto every card as ``shared_name``/``shared_name_source``, and
:func:`attach_shared_names` runs the identical agent-aware claim walk for the
Coding tab's own ``/api/claude-code/sessions`` list — so a live session
resolves to the same state row, and therefore the same title, on both tabs.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import AbstractSet, Any, Dict, FrozenSet, List, Optional, Tuple

from src._log_once import log_once
from src.agents import agent_of
from src.board.cards import card_status, card_summary
from src.board.live.active_issue_claims import CLAIM_DEAD
from src.board.live.copilot_status import copilot_waiting_status, status_row
from src.board.live.state import STATE_STALE_AFTER, age_seconds, parse_iso, utc_now
from src.board.live.transcript import (
    _ExchangeTail,
    _external_row_liveness,
    _last_activity,
    _refine_waiting_status,
    _transcript_overlay,
)
from src.session_model import session_model_label
from src.session_view.conversation import copilot_session
from src.session_view.screen import folder_trust

logger = logging.getLogger(__name__)

# Worktree sibling suffix (``skills/_lib/worktree_claim.py``'s ``<repo>-wt-<N>``)
# stripped so a session built in an isolated worktree still resolves to its
# primary repo's own active-issue marker.
_WORKTREE_SUFFIX_RE = re.compile(r"-wt-\d+$")


def normalize_repo_name(name: str) -> str:
    """Lower-cased repo key for a project/directory name, worktree-suffix
    stripped — see :data:`_WORKTREE_SUFFIX_RE`."""
    return _WORKTREE_SUFFIX_RE.sub("", str(name or "").strip().lower())


def active_issue_repos(
    active_issue_rows: Dict[str, Any],
    claim_states: Optional[Dict[str, str]] = None,
) -> FrozenSet[str]:
    """Distinct lower-cased repo names carrying a live active-issue marker.

    :func:`src.board.live.state.read_active_issues` already prunes stale/malformed
    rows, so every ``repo`` value seen here is a currently-open issue
    workflow — unless ``claim_states`` (keyed like the rows, see
    :func:`src.board.live.active_issue_claims.classify_claims`) positively marks a row
    ``dead``, whose lane is gone and so no longer holds its repo's sessions
    out of ``idle-finished``. ``unknown`` keeps the row, as before.
    This is the cheap, already-fetched-every-poll signal
    :func:`merge_sessions` uses to keep a session's card out of
    ``idle-finished`` while its own repo's issue work is still open —
    coarser than the branch/PR-level evidence the issue itself describes
    (that would need a new ``git``/``gh`` call per session per poll, which
    this Board explicitly never does — see ``scanner.git_status``'s own
    on-demand-only docstring), but free and directionally right: prefer
    under-claiming ``idle-finished`` over asserting it from mere silence.
    """
    states = claim_states or {}
    repos = set()
    for key, row in active_issue_rows.items():
        if states.get(key) == CLAIM_DEAD:
            continue
        if isinstance(row, dict):
            repo = row.get("repo")
            if isinstance(repo, str) and repo.strip():
                repos.add(repo.strip().lower())
    return frozenset(repos)

_EPOCH = datetime.min.replace(tzinfo=timezone.utc)

# One breadcrumb per rejected state id per webapp process. GET /api/board polls
# every five seconds; logging every rejection on every poll would bury the
# useful diagnosis in noise. Bound the set so a very long-lived tray cannot
# accumulate ids without limit.
_LOGGED_SUPPRESSED_ROWS: set[str] = set()
_SUPPRESSED_LOG_CAP = 512

def _normalize_dir(raw: Any) -> str:
    """Forward slashes, lowercase, no trailing slash — the hook-side rule."""
    return str(raw or "").replace("\\", "/").rstrip("/").lower()


def _cwd_agent_key(session: Dict[str, Any]) -> tuple:
    """(normalized project dir, agent) — the cwd fallback's matching grain."""
    return (_normalize_dir(session.get("project_dir")), agent_of(session))


def _match_state_row(
    session: Dict[str, Any],
    unmatched: Dict[str, Dict[str, Any]],
    *,
    ambiguous_cwd: bool = False,
) -> Optional[str]:
    """Claim an agent-compatible state row for one live session.

    A writer-provided ``launcher_session_id`` is exact and wins first. A row
    without it takes the normalized cwd fallback (one naming no ``agent`` is
    the default agent's, :func:`src.agents.agent_of`). Rows carrying a different launcher id are never allowed to
    fall back by cwd — that would reintroduce the same-session collision exact
    identity exists to prevent.

    The cwd fallback also requires the row's ``updated_at`` to be at-or-after
    the session's own ``started_at`` — a row genuinely written by this
    session can never predate the session's existence, so an older row can
    only be some other, unrelated conversation's leftover state in the same
    directory (e.g. a race where this session's own row hasn't landed yet).
    Without this guard the "most recently updated" tie-break could hand a
    brand-new session an hours-old sibling's title.

    ``ambiguous_cwd``: true when 2+ *live* sessions share this
    session's (cwd, agent) — set by :func:`_claim_walk` from the full live
    list, not just the rows still unclaimed. With only recency to go on, the
    cwd fallback has no way to tell which of several live siblings a given
    row actually belongs to; picking the highest-``updated_at`` one anyway
    cross-wires cards to the wrong session's transcript (reproduced live: 3
    concurrent sessions in one directory, all 3 assigned to each other's
    rows). Degrading to no match (``unknown`` card, no transcript) is safer
    than a confident wrong answer — same principle as the ambiguity guard in
    :func:`src.session_view.reading.transcript_locate.find_copilot_transcript`. Sessions that
    carry their own ``launcher_session_id`` (the exact-match path above)
    never reach here, so this only affects legacy/external sessions with no
    launcher id sharing a directory.
    """
    session_id = str(session.get("session_id") or "")
    agent = agent_of(session)
    exact_sid: Optional[str] = None
    exact_stamp = _EPOCH
    for sid, row in unmatched.items():
        launcher_sid = str(row.get("launcher_session_id") or "")
        if launcher_sid and launcher_sid == session_id and agent_of(row) == agent:
            stamp = parse_iso(row.get("updated_at")) or _EPOCH
            if exact_sid is None or stamp > exact_stamp:
                exact_sid, exact_stamp = sid, stamp
    if exact_sid is not None:
        return exact_sid

    if ambiguous_cwd:
        return None

    project_dir_norm = _normalize_dir(session.get("project_dir"))
    if not project_dir_norm:
        return None
    session_started = parse_iso(session.get("started_at")) or _EPOCH
    best_sid: Optional[str] = None
    best_stamp = _EPOCH
    for sid, row in unmatched.items():
        if agent_of(row) != agent or row.get("launcher_session_id"):
            continue
        row_cwd = _normalize_dir(row.get("cwd"))
        if row_cwd != project_dir_norm and not row_cwd.startswith(project_dir_norm + "/"):
            continue
        stamp = parse_iso(row.get("updated_at")) or _EPOCH
        if stamp < session_started:
            continue
        if best_sid is None or stamp > best_stamp:
            best_sid, best_stamp = sid, stamp
    return best_sid


def _claim_walk(
    live: List[Dict[str, Any]], state_rows: Dict[str, Dict[str, Any]]
) -> tuple:
    """Assign state rows to live sessions, newest session first.

    The single source of the claim order — ``merge_sessions`` renders it and
    ``state_row_for_session`` resolves one session's row consistently with
    what the board displays. Returns ``(pairs, leftovers)`` where ``pairs``
    is ``[(session, row-or-None, sid-or-None), ...]`` (the
    ``state_sid`` — the claimed row's own key — rides alongside the row so
    ``merge_sessions`` can put it on the card) and ``leftovers`` the unclaimed
    rows.
    """
    unmatched = dict(state_rows)
    pairs: List[tuple] = []

    def started(sess: Dict[str, Any]) -> datetime:
        return parse_iso(sess.get("started_at")) or _EPOCH

    # Counted over the FULL live list (not the shrinking unmatched-rows
    # walk) — the ambiguity is about how many live sessions are competing
    # for this directory, independent of claim order.
    cwd_agent_counts = Counter(_cwd_agent_key(sess) for sess in live)

    for sess in sorted(live, key=started, reverse=True):
        ambiguous = cwd_agent_counts[_cwd_agent_key(sess)] > 1
        sid = _match_state_row(sess, unmatched, ambiguous_cwd=ambiguous)
        pairs.append((sess, unmatched.pop(sid) if sid else None, sid))
    return pairs, unmatched


def _claimed_transcript_paths(pairs: List[tuple]) -> "set[str]":
    """Transcript paths already backing a live, matched session's own row
    — an unmatched row pointing at the same file is a superseded
    leftover of that same session (re-keyed when a worker moved from one
    issue to the next), not independent evidence of a second live process."""
    claimed: "set[str]" = set()
    for sess, row, _sid in pairs:
        if not sess.get("alive") or not row:
            continue
        path = row.get("transcript_path")
        if path:
            claimed.add(path)
    return claimed


def _live_launcher_session_ids(live: List[Dict[str, Any]]) -> "set[str]":
    """Every currently-alive session-host id — the session-host is the
    authority on which PTYs it owns, so a hook row whose own
    ``launcher_session_id`` is absent from this set is provably dead, however
    recently its transcript happened to be touched."""
    return {
        str(sess.get("session_id"))
        for sess in live
        if sess.get("alive") and sess.get("session_id")
    }


def state_row_for_session(
    live: List[Dict[str, Any]],
    state_rows: Dict[str, Dict[str, Any]],
    session_id: str,
) -> Optional[Dict[str, Any]]:
    """The state row the board's merge assigns to this live session (or None).

    Used by the drill-down endpoint to find a session's
    ``transcript_path`` — the transcript UUID lives only in the hook row,
    never in the session-host record.
    """
    pairs, _ = _claim_walk(live, state_rows)
    for sess, row, _sid in pairs:
        if str(sess.get("session_id")) == str(session_id):
            return row
    return None


def state_sid_for_session(
    live: List[Dict[str, Any]],
    state_rows: Dict[str, Dict[str, Any]],
    session_id: str,
) -> Optional[str]:
    """The *conversation* id (the claimed row's own key) the board's merge
    assigns to this live session, or None — the sibling of
    :func:`state_row_for_session`, resolved through the identical claim walk
    so both answer about the same row.

    A live PTY's own id is the session-host's, not Copilot's; the row's key is
    the id its hook reported. A sub-agent's row carries an id no conversation
    has, so a resume goes through :mod:`src.chief.lanes.conversation`.
    """
    pairs, _ = _claim_walk(live, state_rows)
    for sess, _row, sid in pairs:
        if str(sess.get("session_id")) == str(session_id):
            return sid
    return None


def attach_shared_names(
    live: List[Dict[str, Any]], state_rows: Dict[str, Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Join live session-host sessions with the state file's shared session
    title (``name``/``name_source``), for the Coding tab's
    Running-sessions list.

    Uses the exact same agent-aware :func:`_claim_walk` as :func:`merge_sessions`
    — both consumers must resolve a given live session to the same state row,
    or the Board tab and the Coding tab could show two different titles for
    the same session. Returns new dicts (each session's own fields plus
    ``shared_name``/``shared_name_source``, both ``None`` on no match) — the
    input dicts are never mutated.
    """
    pairs, _ = _claim_walk(live, state_rows)
    return [
        {
            **sess,
            "shared_name": (row or {}).get("name"),
            "shared_name_source": (row or {}).get("name_source"),
        }
        for sess, row, _sid in pairs
    ]


def attach_last_turn(
    live: List[Dict[str, Any]], state_rows: Dict[str, Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Each live session plus ``last_turn_at``: epoch seconds of the
    newest real conversation line (``user``/``assistant``) in its transcript,
    or ``None`` when that cannot be read.

    This is what "Last activity" means for a session nobody is typing into.
    The session-host's ``last_output_at`` is the PTY's last *paint*, so a
    footer refresh, a resize redraw or Claude Code's own periodic update
    check moves it for every session at once; it stays the host's measure for
    its steer and quiet-wait logic and is never a stand-in here. ``None`` is
    unknown, never "now": no state row, no transcript path, an unreadable
    file or no conversation line in the tail all land there.

    Same agent-aware claim walk as :func:`attach_shared_names`, so a session
    resolves to the same state row on every tab. Returns new dicts; the
    input is never mutated. Blocking file IO (one bounded tail read per
    session) - the sessions poll runs it on the hot-poll pool.
    """
    pairs, _ = _claim_walk(live, state_rows)
    out: List[Dict[str, Any]] = []
    for sess, row, _sid in pairs:
        transcript = (row or {}).get("transcript_path")
        stamp = _last_activity(transcript) if transcript else None
        out.append({**sess, "last_turn_at": stamp.timestamp() if stamp else None})
    return out


def attach_transcript_model(live: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each live session plus ``transcript_model`` (the live source of the
    chat header's model pill, which :func:`src.session_model.attach_models`
    reads): the model a Copilot session's event log last put it on
    (:func:`src.session_view.conversation.copilot_session.current_model`).

    ``None`` when there is no readable log or no model record yet. Returns new
    dicts; the input is never mutated. Blocking file IO (one bounded tail read
    per session) - the sessions poll runs it on the hot-poll pool. The Board
    cards keep the flag-only model: their lazy shared tail read is pinned to
    one per card, and the pill is the chat header's.
    """
    out: List[Dict[str, Any]] = []
    for sess in live:
        model = (
            copilot_session.current_model(copilot_session.event_log(sess))
            if agent_of(sess) == "copilot" else None
        )
        out.append({**sess, "transcript_model": model})
    return out


def merge_sessions(
    live: List[Dict[str, Any]],
    state_rows: Dict[str, Dict[str, Any]],
    *,
    now: Optional[datetime] = None,
    active_issue_repos: Optional[AbstractSet[str]] = None,
) -> List[Dict[str, Any]]:
    """Join live session-host sessions with hook state rows into board cards.

    Live sessions are walked newest-first. Exact launcher-session id + agent
    claims win; rows without a launcher id fall back to cwd recency. Later sessions in
    the same directory render ``unknown``. A state row with no live match only
    becomes an external card when recent transcript activity independently
    proves the process still exists — hook state alone is not liveness.
    Waiting statuses are checked against transcript activity — see
    :func:`src.board.live.transcript._transcript_overlay` — and a hook
    ``needs-you`` is then split into ``stalled`` / ``awaiting-decision`` /
    ``tool-pending`` / ``idle-finished`` / ``awaiting-input``
    by :func:`src.board.live.transcript._refine_waiting_status`, so a caller
    never has to fetch the exchange to tell those five apart. The raw
    ``needs-you`` string itself never reaches a card's ``status`` field.
    The
    live session's ``last_output_at`` rides along with ``live_title`` to the
    matched-pairs call site only — a busy title with a genuinely
    stale PTY (no more raw output at all) falls through to this same
    transcript-based logic instead of being trusted blindly; unmatched rows
    have no live PTY to read a freshness stamp from, same scoping as
    ``live_title`` itself.

    ``idle-finished`` gets one more downgrade after that split: a
    clean stop with nothing pending is still only an *absence* of evidence,
    not positive proof the session's own work is done — a turn can end mid
    task (no tool call issued, nothing to structurally detect) just as
    cleanly as a turn that is genuinely finished. Per-session proof would
    need a fresh ``git``/``gh`` call this Board deliberately never makes on
    a poll, so ``active_issue_repos`` (see :func:`active_issue_repos`) is the
    cheap, already-fetched substitute: an ``idle-finished`` card whose repo
    still has an open issue workflow is reported ``awaiting-input`` instead
    — a coarser, repo-level check that can occasionally keep a genuinely
    finished session in view, which is exactly the asymmetry wanted here
    (under-claim, don't over-claim).

    Live-session cards also carry ``state_sid`` — the claimed state row's own
    key (``None`` when unmatched) — so a Slack ping's deep link, which only
    knows the hook's transcript UUID, can still resolve to the right card
    . State-only cards don't get one: they have no
    session-host id and no drawer target, so a deep link to one is out of scope.

    Blocking file IO (a transcript stat plus up to two bounded tail reads per
    waiting card — the activity window and one shared
    :class:`src.board.live.transcript._ExchangeTail`) — the polls run it on the
    hot-poll pool, the chief's doorbell on the board-files pool.
    """
    now = now or utc_now()
    active_repos = active_issue_repos or frozenset()
    cards: List[Dict[str, Any]] = []
    pairs, unmatched = _claim_walk(live, state_rows)
    for sess, row, sid in pairs:
        cards.append(_live_card(sess, row, sid, now, active_repos))

    claimed_transcripts = _claimed_transcript_paths(pairs)
    live_launcher_session_ids = _live_launcher_session_ids(live)

    for sid, row in unmatched.items():
        card = _external_card(
            sid, row, now, active_repos,
            claimed_transcripts=claimed_transcripts,
            live_launcher_session_ids=live_launcher_session_ids,
        )
        if card is not None:
            cards.append(card)

    return cards


def derive_card_status(
    row: Optional[Dict[str, Any]],
    anchor: Optional[datetime],
    *,
    now: datetime,
    project: Any,
    active_repos: AbstractSet[str],
    process_confirmed: bool = True,
    live_title: Optional[str] = None,
    last_output_at: Optional[float] = None,
) -> Tuple[str, Optional[datetime]]:
    """A card's ``(status, age-anchor)`` from its claimed state row, if any.

    The one ordered derivation for live and external cards alike:

    1. a raw stamp outside :data:`src.board.cards.card_status.HOOK_STAMPS` is
       ``unknown``;
    2. :func:`src.board.live.transcript._transcript_overlay` overrides a waiting
       stamp from the live title and the transcript;
    3. :func:`src.board.live.transcript._refine_waiting_status` splits
       ``needs-you`` into a card value, or for a Copilot row
       :func:`src.board.live.copilot_status.copilot_waiting_status`, which reads
       Copilot's own event log;
    4. ``idle-finished`` in a repo with an open issue workflow reads
       ``awaiting-input``: a clean stop is only an absence of evidence.

    An external card passes ``process_confirmed=False`` (no process evidence,
    so no ``stalled``) and no live title.
    """
    raw_status = (row or {}).get("status")
    status = raw_status if raw_status in card_status.HOOK_STAMPS else card_status.UNKNOWN
    tail = _ExchangeTail((row or {}).get("transcript_path"))
    status, anchor = _transcript_overlay(
        row, status, anchor, now=now, live_title=live_title,
        last_output_at=last_output_at, tail=tail, process_confirmed=process_confirmed,
    )
    if status == card_status.NEEDS_YOU_STAMP and row and agent_of(row) == "copilot":
        status = copilot_waiting_status(row.get("transcript_path"))
    else:
        status = _refine_waiting_status(status, tail)
    if status == card_status.IDLE_FINISHED and normalize_repo_name(project) in active_repos:
        status = card_status.AWAITING_INPUT
    return status, anchor


def _parked_on_prompt(sess: Dict[str, Any], row: Optional[Dict[str, Any]], status: str) -> bool:
    """Whether a ``working`` Copilot lane is held open by a question, a permission prompt or a plan to approve.

    Copilot keeps the turn open while either waits on a person, so no ``agentStop``
    fires and the hooks leave the row ``working``; the event log is the only
    witness. Answering closes the call, so the next poll reads ``working`` again.
    """
    if status != card_status.WORKING or agent_of(sess) != "copilot":
        return False
    facts = card_summary.turn_facts(
        (row or {}).get("transcript_path") or copilot_session.event_log(sess))
    return facts is not None and bool(facts.permission or facts.question or facts.plan)


def _live_card(
    sess: Dict[str, Any], row: Optional[Dict[str, Any]], sid: Optional[str],
    now: datetime, active_repos: AbstractSet[str],
) -> Dict[str, Any]:
    """The card for one live session and the state row it claimed, if any."""
    project_dir = sess.get("project_dir")
    project = (row or {}).get("project") or Path(str(project_dir or "")).name
    said = status_row(sess, row)
    anchor = (parse_iso(said.get("updated_at")) if said else None) or (
        parse_iso(sess.get("started_at"))
    )
    status, anchor = derive_card_status(
        said, anchor, now=now, project=project, active_repos=active_repos,
        live_title=sess.get("live_title"),
        last_output_at=sess.get("last_output_at"),
    )
    # Copilot's folder-trust dialog reads nothing until answered and fires no
    # hook, so the card would sit as ``unknown``: a human has to look, so it is
    # a decision, named by ``folder_trust`` (the folder's name, "" otherwise).
    trust = folder_trust.pending_for_session(sess)
    if trust is not None or _parked_on_prompt(sess, said, status):
        status = card_status.AWAITING_DECISION
    return {
        "session_id": sess.get("session_id"),
        "state_sid": sid,
        "kind": sess.get("kind"),
        "agent": sess.get("agent"),
        "label": sess.get("label") or "",
        "project_dir": project_dir,
        "name": sess.get("name"),
        "alive": bool(sess.get("alive", True)),
        "started_at": sess.get("started_at"),
        "live_title": sess.get("live_title") or "",
        "prompt_title": sess.get("prompt_title") or "",
        "manual_title": sess.get("manual_title") or "",
        "model": session_model_label(sess),
        "shared_name": (row or {}).get("name"),
        "shared_name_source": (row or {}).get("name_source"),
        "project": project,
        "status": status,
        "folder_trust": folder_trust.folder_name(trust.folder) if trust is not None else "",
        "age_seconds": age_seconds(anchor, now),
    }


def _external_card(
    sid: str, row: Dict[str, Any], now: datetime, active_repos: AbstractSet[str], *,
    claimed_transcripts: AbstractSet[str], live_launcher_session_ids: AbstractSet[str],
) -> Optional[Dict[str, Any]]:
    """The external card for an unclaimed state row, or ``None`` when it is
    cold or its process cannot be shown to still exist."""
    stamp = parse_iso(row.get("updated_at"))
    if stamp is None or now - stamp > STATE_STALE_AFTER:
        return None  # cold leftovers: not worth a card
    cwd = row.get("cwd")
    project = row.get("project") or Path(str(cwd or "")).name
    status, anchor = derive_card_status(
        row, stamp, now=now, project=project, active_repos=active_repos,
        process_confirmed=False,
    )
    externally_live, reason = _external_row_liveness(
        row, now,
        claimed_transcripts=claimed_transcripts,
        live_launcher_session_ids=live_launcher_session_ids,
    )
    if not externally_live:
        log_once(
            _LOGGED_SUPPRESSED_ROWS, sid, _SUPPRESSED_LOG_CAP, logger.info,
            "ℹ️ Board suppressed unverifiable state row %s (%s, %s): %s",
            sid[:8], project, status, reason,
        )
        return None
    return {
        "session_id": None,
        "kind": "external",
        "agent": agent_of(row),
        "project_dir": cwd,
        "name": str(project),
        # The row carries no pid and the session-host does not own the
        # process, so liveness is unknown: ``None``, never ``False``.
        "alive": None,
        "started_at": None,
        "live_title": "",
        "prompt_title": "",
        "manual_title": "",
        "shared_name": row.get("name"),
        "shared_name_source": row.get("name_source"),
        "project": str(project),
        "status": status,
        "age_seconds": age_seconds(anchor, now),
        # Only a literal ``true`` counts: a row written before the hook
        # recorded the flag, or any other value, is an ordinary session.
        "job_run": row.get("job_run") is True,
    }
