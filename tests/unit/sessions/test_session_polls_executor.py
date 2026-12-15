"""#1605: the Chat pane's per-session polls leave the default executor free
while a transcript read hangs.

A file-system call on a large live PTY transcript stalled for tens of seconds
(#1597). ``/context``, ``/plan-picker``, ``/transcript`` and the Board
drawer's ``/exchange`` each held one of the loop's default-executor threads
for as long as their read stalled, so a few open Chat panes filled the pool,
and ``POST /input`` (the phone's message send) queued behind them. Each test
here hangs one endpoint's read (a fake stalled file), polls it more times
than the default executor has threads, and asserts that a trivial
``asyncio.to_thread`` call and a message send still answer while the read is
held.

No assertion measures how fast something answered: a saturated CPU stretches
any wall-clock bound without a pool leaking. A stall holds until the test
releases it, far longer than :data:`_CEILING_S`, so "answered while the read
was still held" is the proof, and the ceiling is only how long a leaking pool
is waited on before the test fails.
"""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict

import httpx
import pytest

from app.webapp import hot_poll

# A stall outlives the ceiling, so an answer inside the ceiling arrived while
# the read was still held, however slow the box is.
_HANG_S = 60.0
_CEILING_S = 15.0
# More polls than the default executor gets threads below, so pre-#1605 code
# fills it with stalled reads.
_POLLS = 4
_DEFAULT_WORKERS = 2
_DEFAULT_PREFIX = "default-exec"

_LIVE = {
    "session_id": "s1", "kind": "pty", "agent": "copilot", "alive": True,
    "rows": 40, "cols": 60, "project_dir": "C:/stub/proj",
}


class _Stall:
    """A read that blocks until released (or :data:`_HANG_S` passes)."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.entered = threading.Event()
        self.release = threading.Event()
        self.threads: set = set()

    def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        self.threads.add(threading.current_thread().name)
        self.entered.set()
        self.release.wait(_HANG_S)
        return self.answer


def _no_vt_screen(monkeypatch) -> None:
    from app.webapp.routers import session_screen

    async def no_frame(*_args: Any) -> None:
        return None

    monkeypatch.setattr(session_screen, "read_vt_screen", no_frame)


def _stall_screen(monkeypatch, _tmp_path) -> _Stall:
    from app.webapp.routers import session_screen

    _no_vt_screen(monkeypatch)
    stall = _Stall(([], None))
    monkeypatch.setattr(session_screen, "read_live_sessions", stall)
    return stall


def _stall_transcript(monkeypatch, tmp_path) -> _Stall:
    from app.webapp.routers import session_transcript
    from src.session_view import transcript_source

    native = tmp_path / "native.jsonl"
    native.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        session_transcript.transcript_source, "resolve",
        lambda *a: transcript_source.Source(native, "recorded"),
    )
    monkeypatch.setattr(session_transcript, "read_live_sessions", lambda _port: ([_LIVE], None))
    stall = _Stall({"entries": [], "reset": False, "size": 0})
    monkeypatch.setattr(session_transcript, "transcript_tail", stall)
    return stall


def _stall_exchange(monkeypatch, _tmp_path) -> _Stall:
    from app.webapp.routers import board as board_router

    stall = _Stall({"available": False, "reason": "no_transcript"})
    monkeypatch.setattr(board_router, "resolve_exchange", stall)
    return stall


_ENDPOINTS: Dict[str, tuple] = {
    "context": ("/api/claude-code/sessions/s1/context", _stall_screen),
    "transcript": ("/api/claude-code/sessions/s1/transcript?after=0&size=0", _stall_transcript),
    "exchange": ("/api/board/sessions/s1/exchange", _stall_exchange),
}


@pytest.fixture
def chat_app(webapp_client, monkeypatch):
    from src import middleware

    monkeypatch.setattr(middleware.trust, "LOOPBACK_HOSTS",
                        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}))
    _, app, overrides = webapp_client
    session = overrides["session"]
    session.list_sessions.return_value = [_LIVE]
    session.send_input.return_value = {
        "delivered": True, "ingested": True, "submitted": True,
        "submit_confirmed": True, "reason": "ok",
    }
    return app


async def _while_held(what: str, awaitable: Any) -> Any:
    """Await ``awaitable``; fail naming ``what`` when it is still waiting after
    :data:`_CEILING_S`. The stalled reads outlive that, so a call that only
    finishes once they release was queued behind them."""
    try:
        return await asyncio.wait_for(awaitable, _CEILING_S)
    except asyncio.TimeoutError:
        raise AssertionError(f"{what} was still queued after {_CEILING_S:.0f}s: a pool is exhausted") from None


def _default_executor() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=_DEFAULT_WORKERS, thread_name_prefix=_DEFAULT_PREFIX)


async def _until(check: Callable[[], bool], timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "the stalled read was never reached"
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("name", list(_ENDPOINTS))
def test_a_stalled_poll_leaves_the_default_executor_and_sends_free(
    chat_app, monkeypatch, tmp_path, name
):
    path, install = _ENDPOINTS[name]
    stall = install(monkeypatch, tmp_path)

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(_default_executor())
        transport = httpx.ASGITransport(app=chat_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            polls = [asyncio.create_task(client.get(path)) for _ in range(_POLLS)]
            try:
                await _until(stall.entered.is_set)
                await asyncio.sleep(0.1)  # the other polls queue behind the stall
                await _while_held(
                    f"a to_thread call behind stalled {name} polls", asyncio.to_thread(lambda: None)
                )
                sent = await _while_held(
                    f"a message send behind stalled {name} polls",
                    client.post("/api/claude-code/sessions/s1/input", json={"data": "hi", "submit": True}),
                )
            finally:
                stall.release.set()
                await asyncio.gather(*polls, return_exceptions=True)
        return sent.status_code

    status = asyncio.run(run())
    assert status == 200
    assert stall.threads, "the stalled read never ran on a thread"
    assert not any(t.startswith(_DEFAULT_PREFIX) for t in stall.threads), (
        f"the {name} poll's read ran on the default executor: {sorted(stall.threads)}"
    )


def test_a_stalled_context_poll_answers_stale_and_a_fresh_one_is_unchanged(
    chat_app, monkeypatch, tmp_path
):
    """The first answer is the route's payload exactly; once the read hangs,
    the next poll gets that answer back, marked stale, while the read is still
    held."""
    from app.webapp.routers import session_screen

    _no_vt_screen(monkeypatch)
    calls = {"n": 0}
    stall = _Stall(([_LIVE], None))

    def read_once_then_hang(port):
        calls["n"] += 1
        return ([_LIVE], None) if calls["n"] == 1 else stall(port)

    monkeypatch.setattr(session_screen, "read_live_sessions", read_once_then_hang)

    async def run():
        transport = httpx.ASGITransport(app=chat_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = (await client.get("/api/claude-code/sessions/s1/context")).json()
            second = (await _while_held(
                "the context poll behind a hung read", client.get("/api/claude-code/sessions/s1/context")
            )).json()
            stall.release.set()
        return first, second

    first, second = asyncio.run(run())
    assert first == {"available": False, "percent": None, "percent_stale": False,
                     "ai_credits": None, "reason": "no_screen"}
    assert second["stale"] is True
    assert second["age_seconds"] >= 0
    assert {k: second[k] for k in first} == first


def test_session_polls_share_a_build_only_for_the_same_request(webapp_client):
    _, app, _ = webapp_client
    a = hot_poll.session_poll(app.state, "GET transcript", "s1", None, 10, 20, 50, None)
    assert hot_poll.session_poll(app.state, "GET transcript", "s1", None, 10, 20, 50, None) is a
    assert hot_poll.session_poll(app.state, "GET transcript", "s1", None, 20, 30, 50, None) is not a
    assert hot_poll.session_poll(app.state, "GET transcript", "s2", None, 10, 20, 50, None) is not a
    assert hot_poll.session_poll(app.state, "GET context", "s1") is not a
    assert a.pool is hot_poll.SESSION_READS_POOL


def test_idle_session_polls_are_dropped_past_the_cap(webapp_client, monkeypatch):
    _, app, _ = webapp_client
    monkeypatch.setattr(hot_poll, "SESSION_POLLS_MAX", 3)
    for n in range(3):
        hot_poll.session_poll(app.state, "GET transcript", "s1", n)
    hot_poll.session_poll(app.state, "GET transcript", "s1", 99)
    assert list(app.state.session_polls) == [("GET transcript", "s1", 99)]


def test_a_session_poll_builds_off_the_default_executor():
    poll = hot_poll.HotPoll("test", pool=hot_poll.SESSION_READS_POOL, mark_fresh=False)

    async def build(steps):
        return {"thread": await steps.run("name", lambda: threading.current_thread().name)}

    body = asyncio.run(poll.get(build))
    assert body == {"thread": body["thread"]}, "a fresh answer carries no stale marker"
    assert body["thread"].startswith("session-reads")


def test_a_failed_build_logs_its_cause(caplog):
    poll = hot_poll.HotPoll("GET /api/board")

    async def build(steps):
        raise RuntimeError("state file unreadable")

    with caplog.at_level("WARNING", logger="launcher.slowreq"):
        with pytest.raises(RuntimeError):
            asyncio.run(poll.get(build))
    assert "GET /api/board build failed: RuntimeError: state file unreadable" in caplog.text


def test_mixed_concurrent_polls_exhaust_no_pool_and_still_answer(
    chat_app, monkeypatch, tmp_path
):
    """18 polls at once: three each of the Board, the session list and the four
    Chat reads, every Chat read stalled. The Board and the session list still
    answer, and a send and a plain to_thread call do not queue behind them."""
    # Context and the plan picker share one screen read, so one stall each install.
    installs = dict.fromkeys(install for _path, install in _ENDPOINTS.values())
    stalls = [install(monkeypatch, tmp_path) for install in installs]
    paths = [path for path, _install in _ENDPOINTS.values()]
    paths += ["/api/board", "/api/claude-code/sessions"]

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(_default_executor())
        transport = httpx.ASGITransport(app=chat_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            polls = {
                path: [asyncio.create_task(client.get(path)) for _ in range(3)] for path in paths
            }
            try:
                for stall in stalls:
                    await _until(stall.entered.is_set)
                hot = await _while_held(
                    "the Board and session list behind stalled Chat reads",
                    asyncio.gather(*polls["/api/board"], *polls["/api/claude-code/sessions"]),
                )
                await _while_held(
                    "a to_thread call behind stalled Chat reads", asyncio.to_thread(lambda: None)
                )
                sent = await _while_held(
                    "a message send behind stalled Chat reads",
                    client.post("/api/claude-code/sessions/s1/input", json={"data": "hi", "submit": True}),
                )
            finally:
                for stall in stalls:
                    stall.release.set()
                await asyncio.gather(*(t for ts in polls.values() for t in ts), return_exceptions=True)
        return [r.status_code for r in hot], sent.status_code

    hot_codes, sent_status = asyncio.run(run())
    assert hot_codes == [200] * 6
    assert sent_status == 200


@pytest.fixture
def small_poll_pools():
    """Both poll pools at four threads, so 20 polls certainly fill them."""
    from src.webapp_settings import performance

    hot_poll.resize_pools(4, 4)
    yield
    hot_poll.resize_pools(performance.default("pool_hot_poll"), performance.default("pool_session_reads"))


def test_twenty_stalled_hot_polls_leave_sends_healthz_and_static_unaffected(
    chat_app, monkeypatch, tmp_path, small_poll_pools
):
    """20 hot polls at once, every build stalled: two Board, two session-list
    and 16 transcript ticks on distinct cursors. Both poll pools fill and
    queue; a send, ``/healthz`` and a static asset still answer at once, and
    the diagnostics pool report shows the queue where it is."""
    from src import board as board_mod
    from src import request_timing
    from src.board import owner_checks

    board_stall, list_stall = _Stall([]), _Stall(None)
    monkeypatch.setattr(board_mod, "jobs_attention", board_stall)
    monkeypatch.setattr(owner_checks, "needs_count", list_stall)
    tail_stall = _stall_transcript(monkeypatch, tmp_path)
    paths = ["/api/board"] * 2 + ["/api/claude-code/sessions"] * 2
    paths += [f"/api/claude-code/sessions/s1/transcript?after=0&size=0&limit={n}" for n in range(1, 17)]
    stalls = (board_stall, list_stall, tail_stall)

    async def answered(client, name: str, method: str, path: str, **kwargs: Any) -> int:
        resp = await _while_held(
            f"{name} behind 20 stalled hot polls", client.request(method, path, **kwargs)
        )
        return resp.status_code

    async def run():
        transport = httpx.ASGITransport(app=chat_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            polls = [asyncio.create_task(client.get(path)) for path in paths]
            try:
                for stall in stalls:
                    await _until(stall.entered.is_set)
                await _until(lambda: request_timing.pool_snapshot()["session-reads"]["waiting"] > 0)
                pools = request_timing.pool_snapshot()
                answers = {
                    "send": await answered(client, "send", "POST", "/api/claude-code/sessions/s1/input",
                                           json={"data": "hi", "submit": True}),
                    "healthz": await answered(client, "healthz", "GET", "/healthz"),
                    "static": await answered(client, "static", "GET", "/static/api.js"),
                }
                still_polling = sum(not p.done() for p in polls)
            finally:
                for stall in stalls:
                    stall.release.set()
                await asyncio.gather(*polls, return_exceptions=True)
        return pools, answers, still_polling

    pools, answers, still_polling = asyncio.run(run())
    for name, status in answers.items():
        assert status == 200, f"{name} answered {status} behind stalled polls"
    assert still_polling == len(paths), "a poll finished early, so the pools were never full"
    assert pools["session-reads"]["running"] == pools["session-reads"]["limit"] == 4
    assert pools["hot-poll"]["running"] >= 2
