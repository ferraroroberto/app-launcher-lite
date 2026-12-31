"""The Board events web push watches for while nobody has the app open.

Each beat (:data:`TICK_SECONDS`) does, cheapest first:

* delivers the pushes held through a device's quiet hours, once they are over;
* when a device has Chief questions or Lane merged on, re-reads the chief's
  plan if its file changed: a question nobody has answered yet pushes once
  (keyed by its id, so a restart does not repeat it), and a queue row that
  turns ``merged`` pushes once;
* when a device has Your session needs you on, joins the live sessions the
  way the Board does and pushes once for each card that newly lands in Your
  turn;
* when a device has Job failed on, compares the forge cache's red default-branch
  pipelines (:func:`src.clients.gitlab.snapshot`, filled by the Board's own
  refresh) and pushes once for each newly red pipeline id.

With no device subscribed to a kind, its part costs one small file read. The
first beat of a process only records the merged rows, the Your turn cards and
the red pipelines it finds, so a restart never replays them. A Job failure is
sent where it is detected (:mod:`src.notifications`).
Armed by the canonical checkout's lifespan alone; :func:`src.web_push.notify`
checks the instance again before any send.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from app.webapp import chief_doorbell
from app.webapp.route_pools import BOARD_FILES, SESSION_HOST, run_on
from app.webapp.routers.board.board_chief import _reconcile_chief_labels
from app.webapp.routers.board.board_spawn import read_live_sessions
from src import board, web_push
from src.board.live import active_issue_claims
from src.chief.planning import answers as chief_answers
from src.chief.planning.queue_status import QueueStatus
from src.clients import gitlab as forge

logger = logging.getLogger(__name__)

#: A question or a stopped session reaches the phone within half a minute.
TICK_SECONDS = 30.0


def _question_key(item: Dict[str, Any]) -> str:
    """The chief's own id, else a hash of the question, so a rewrite of the plan
    with the same question does not push again."""
    if item.get("id"):
        return str(item["id"])
    return hashlib.sha256(str(item.get("question") or "").encode("utf-8")).hexdigest()[:12]


def _row_key(row: Dict[str, Any]) -> str:
    return f"{row.get('repo') or ''}{row.get('ref') or ''}"


class Watch:
    """What one beat compares against: the plan file's stamp, the merged rows
    and the Your turn cards of the previous beat."""

    def __init__(self) -> None:
        self._plan_stamp: Optional[Tuple[int, int]] = None
        self._merged: Optional[Set[str]] = None
        self._your_turn: Optional[Set[str]] = None
        self._ci_stamp: Optional[str] = None
        self._ci_seen: Optional[Set[str]] = None

    def ci_events(self, ci: Dict[str, Any]) -> List[Tuple[str, str, str]]:
        """``(key, title, body)`` for each default-branch pipeline newly red in the forge snapshot.

        ``ci`` is the snapshot's ``ci`` block. A snapshot never filled, or the
        one already compared, yields nothing. The first filled snapshot only
        records the pipelines red in it, so a pipeline that was red before the
        watch looked (a restart, a device switching the kind on) is never
        pushed. An unreadable project is not red, and a pipeline already seen
        red stays seen when a later read fails and recovers.
        """
        stamp = ci.get("fetched_at")
        if stamp is None or stamp == self._ci_stamp:
            return []
        self._ci_stamp = stamp
        red = {
            str(state["pipeline_id"]): str(state.get("repo") or key)
            for key, state in (ci.get("projects") or {}).items()
            if state.get("state") == forge.CI_RED and state.get("pipeline_id") is not None
        }
        first = self._ci_seen is None
        fresh = [] if first else sorted(set(red) - (self._ci_seen or set()))
        self._ci_seen = (self._ci_seen or set()) | set(red)
        return [(f"pipeline:{pid}", "Board: pipeline failed", f"{red[pid]}: pipeline failed") for pid in fresh]

    def plan_changed(self, plan_file: Path) -> bool:
        try:
            st = plan_file.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = (0, 0)
        if stamp == self._plan_stamp:
            return False
        self._plan_stamp = stamp
        return True

    def plan_events(self, plan: Dict[str, Any]) -> List[Tuple[str, str, str, str]]:
        """``(kind, key, title, body)`` for each new question and newly merged row."""
        if plan.get("state") != "ok":
            return []
        events: List[Tuple[str, str, str, str]] = []
        answered = set(plan.get("answered") or [])
        for index, item in enumerate(plan.get("waiting_on_owner") or []):
            if chief_answers.item_key(item, index) in answered:
                continue
            ref = item.get("ref") or ""
            text = item.get("question") or item.get("text") or ""
            events.append((
                web_push.KIND_CHIEF_QUESTION, _question_key(item),
                "Board: the chief asks", f"{ref}: {text}" if ref else text,
            ))
        merged = {
            _row_key(row): row for row in plan.get("history") or []
            if row.get("status") == QueueStatus.MERGED
        }
        if self._merged is not None:
            for key in sorted(set(merged) - self._merged):
                row = merged[key]
                label = row.get("ref") or ""
                if row.get("repo") and label.startswith("#"):
                    label = f"{row['repo']}{label}"
                events.append((
                    web_push.KIND_LANE_MERGED, key,
                    "Board: a lane merged", f"{label}: {row.get('title') or ''}".strip(": "),
                ))
        self._merged = set(merged)
        return events

    def your_turn_events(self, cards: List[Dict[str, Any]]) -> List[Tuple[str, str, str]]:
        """``(sid, title, body)`` for each card that newly needs the owner."""
        current: Dict[str, Dict[str, Any]] = {}
        for card in cards:
            sid = card.get("session_id") or card.get("state_sid")
            if sid:
                # A chief is here for its unread mail, whatever its status does meanwhile.
                reason = "mailbox" if "mailbox_unread_seconds" in card else card.get("status")
                current[f"{sid}:{reason}"] = card
        first = self._your_turn is None
        fresh = [] if first else sorted(set(current) - (self._your_turn or set()))
        self._your_turn = set(current)
        events = []
        for key in fresh:
            card = current[key]
            sid = str(card.get("session_id") or card.get("state_sid"))
            name = card.get("manual_title") or card.get("shared_name") or card.get("name") or card.get("project") or "session"
            summary = card.get("summary") or {}
            status = "mailbox unread" if "mailbox_unread_seconds" in card else str(card.get("status") or "").replace("-", " ")
            need = summary.get("needs") or summary.get("text") or status
            events.append((sid, "Board: your session needs you", f"{name}: {need}"))
        return events


def _your_turn_cards(cfg: Any) -> Optional[List[Dict[str, Any]]]:
    """The Board's Your turn session cards; ``None`` when the session list is unreadable."""
    live, error = read_live_sessions(cfg.session_host_port)
    if error is not None:
        return None
    state = board.read_sessions_state(Path(cfg.sessions_state_file))
    live = _reconcile_chief_labels(live, state["rows"], cfg.fleet_config_dir)
    active = board.read_active_issues(Path(cfg.sessions_state_file).with_name("active-issues.json"))
    claim_states = active_issue_claims.classify_claims(
        active["rows"],
        live_session_ids=board._live_launcher_session_ids(live),
        fleet_config_dir=Path(cfg.fleet_config_dir),
    )
    cards = board.overlaid_cards(
        live, state["rows"], active["rows"], claim_states,
        chief_unread_seconds=chief_doorbell.unread_mailbox_age(cfg),
    )
    return board.build_board(cards, {}, [])["your_turn"]


async def tick_once(cfg: Any, watch: Watch) -> None:
    await run_on(BOARD_FILES, web_push.flush_held)
    plan_kinds = (
        web_push.subscribers_for(web_push.KIND_CHIEF_QUESTION)
        or web_push.subscribers_for(web_push.KIND_LANE_MERGED)
    )
    plan_file = Path(cfg.chief_plan_file)
    if plan_kinds and watch.plan_changed(plan_file):
        plan = await run_on(
            BOARD_FILES, chief_answers.read_plan_with_answers, plan_file, cfg.gitlab_group, cfg.gitlab_host,
        )
        events = watch.plan_events(plan)
        logger.info("ℹ️ web push watch: plan %s, %d event(s)", plan["state"], len(events))
        for kind, key, title, body in events:
            await run_on(BOARD_FILES, web_push.notify, kind, key, title, body, "/?board=chief")
    if web_push.subscribers_for(web_push.KIND_FAILED):
        # A memory read of the Board's own forge refresh: no pipeline call is made here.
        for key, title, body in watch.ci_events(forge.snapshot()["ci"]):
            await run_on(BOARD_FILES, web_push.notify, web_push.KIND_FAILED, key, title, body, "/?board=other")
    if web_push.subscribers_for(web_push.KIND_NEEDS_YOU):
        cards = await run_on(SESSION_HOST, _your_turn_cards, cfg)
        if cards is not None:
            events = watch.your_turn_events(cards)
            if events:
                logger.info("ℹ️ web push watch: %d session(s) newly in Your turn", len(events))
            for sid, title, body in events:
                # Each landing in Your turn is its own event: the watch already
                # pushes only on the change, so the key needs only to be new.
                key = f"{sid}:{time.time_ns()}"
                await run_on(
                    BOARD_FILES, web_push.notify, web_push.KIND_NEEDS_YOU, key, title, body,
                    f"/?board={sid}",
                )


async def tick_forever(app: Any) -> None:
    watch = Watch()
    while True:
        cfg = getattr(app.state, "webapp_config", None)
        if cfg is not None:
            try:
                await tick_once(cfg, watch)
            except Exception:  # noqa: BLE001 — one bad beat must not end the watch
                logger.exception("❌ web push watch beat failed")
        await asyncio.sleep(TICK_SECONDS)
