"""Shared plumbing for the loopback sibling-app HTTP clients.

The loopback clients (``session_client`` among them) each talk to a
same-host sibling app over loopback and make the *same* three decisions on
every call: a transport failure (``requests.RequestException``) maps to a 503,
a ``>= 400`` upstream response surfaces with its own status (preferring the
body's ``detail``), and a non-JSON body either collapses to ``{}`` or raises.
This module owns that decision once, plus the per-call
``InsecureRequestWarning`` suppression every ``verify=False`` loopback call
would otherwise emit — so each per-service client shrinks to a list of
endpoint signatures delegating here.

Each client declares a trivial :class:`LoopbackError` subclass (e.g.
``VoiceTranscriberError``) so callers keep catching one service's failures
without catching another's; the shared ``status``-carrying ``__init__`` lives
on the base.

Every call also shares one pooled, keep-alive :data:`SESSION` —
a bare ``requests.get``/``requests.request`` opens a fresh TCP connection per
call, and each closed connection parks its ephemeral port in ``TIME_WAIT`` for
~120 s on Windows. The Board and Coding tabs poll the session-host
continuously, so that was measured holding 145 such sockets to ``:8466`` at a
single sample. ``SESSION`` is built once at import and never reconfigured per
call — ``requests.Session`` is not thread-safe for *configuration* mutation,
but plain request dispatch on a shared ``HTTPAdapter`` pool is fine across the
several route-pool worker threads that share it concurrently.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Type

import requests
import urllib3
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

# The sibling apps serve self-signed loopback certs, so every loopback call
# passes verify=False — which makes urllib3 emit a per-call
# InsecureRequestWarning that would otherwise flood the log (the connection is
# loopback-only anyway). Suppress it once here; every client inherits the
# silence by importing this module.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# The Board fans polls out across every open PTY session concurrently, so
# requests' default pool_maxsize of 10 undersizes this — size it deliberately.
_POOL_SIZE = 20

SESSION = requests.Session()
# A PC's proxy or REQUESTS_CA_BUNDLE setting is about the outside network, never about its own loopback.
SESSION.trust_env = False
_adapter = HTTPAdapter(pool_connections=_POOL_SIZE, pool_maxsize=_POOL_SIZE)
# security-exempt: only sizes the pool for http:// URLs callers already use (the loopback
# session-host serves no TLS); it never turns an https:// request into a plain one.
SESSION.mount("http://", _adapter)
SESSION.mount("https://", _adapter)


def was_refused(exc: BaseException) -> bool:
    """True when a ConnectionRefusedError sits anywhere in the exception chain."""
    seen = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, ConnectionRefusedError):
            return True
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    return False


def pooled_request(
    method: str, url: str, *, timeout: float, verify: bool = True,
    retry_dropped: bool = True, **kwargs: Any
) -> requests.Response:
    """One call over the shared keep-alive pool, retried once on a dropped
    connection.

    A pooled connection can go stale between calls — most commonly a
    session-host restart closing sockets it still held open. urllib3 usually
    detects and silently reopens a dead pooled socket before sending (verified
    empirically against a live restart), but the rarer race where the peer
    closes mid-send still surfaces as ``requests.exceptions.ConnectionError``
    before any bytes reach the server. Retrying that case is safe even for
    non-idempotent methods — the failed attempt never left the client — so a
    session-host restart surfaces as a clean reconnect rather than a spurious
    error on the next poll.

    A connection that was never made (refused, or the connect timed out) is
    not retried: the second attempt fails the same way and only doubles the
    wait, about 2 s for each refused connect on Windows.

    ``retry_dropped=False`` is for a call that must never run twice: a
    connection the peer drops after reading the body raises the same error,
    and a second message send would type the text again.
    """
    try:
        # security-exempt: this module's whole job is calls to sibling services on 127.0.0.1; each caller
        # builds its URL from its own configured port. A caller that fetches a URL from outside (a link
        # in a transcript) uses safe_outbound instead and never reaches this pool.
        return SESSION.request(method, url, timeout=timeout, verify=verify, **kwargs)
    except requests.exceptions.ConnectionError as exc:
        never_made = isinstance(exc, requests.exceptions.ConnectTimeout) or was_refused(exc)
        if never_made or not retry_dropped:
            raise
        # security-exempt: the same loopback call as above, repeated once after a dropped connection.
        return SESSION.request(method, url, timeout=timeout, verify=verify, **kwargs)


class LoopbackError(RuntimeError):
    """Base for the per-service loopback-client errors.

    Carries the HTTP ``status`` the webapp router re-raises to the phone
    (``HTTPException(status_code=exc.status, detail=str(exc))``).
    """

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


def detail(resp: Any, service: str) -> str:
    """The cleanest message we can surface for a ``>= 400`` response: the
    upstream body's ``detail`` field when present, else a bare status line.
    Duck-typed: a ``requests`` or an ``httpx`` response."""
    try:
        body = resp.json()
        if isinstance(body, dict) and body.get("detail"):
            return str(body["detail"])
    except ValueError:
        pass
    return f"{service} HTTP {resp.status_code}"


def request(
    method: str,
    url: str,
    *,
    error: Type[LoopbackError],
    service: str,
    timeout: float,
    verify: bool = True,
    allow_empty: bool = True,
    read_timeout_status: Optional[int] = None,
    retry_dropped: bool = True,
    **kwargs: Any,
) -> Any:
    """Make one loopback HTTP call and apply the shared error mapping.

    ``error`` is the per-service :class:`LoopbackError` subclass to raise and
    ``service`` the human label used in generated messages. A transport
    failure becomes a 503; a ``>= 400`` response is raised with its own status;
    a non-JSON body returns ``{}`` when ``allow_empty`` (the default), else
    raises a 502. ``read_timeout_status`` (default ``None``) splits one case out
    of the transport failures: a *read* timeout — the peer accepted the call and
    never answered in time — raises that status with a "still working" message
    instead of the 503 "unreachable" a refused or timed-out connect gets, for a
    caller whose upstream legitimately runs long. ``retry_dropped``
    rides to :func:`pooled_request`. ``**kwargs`` (``json``, ``params``, ``files``, ``data``,
    ``headers``, ...) flow straight to ``requests.request``.
    """
    try:
        # security-exempt: the shared loopback client; `url` is a sibling service's address on this PC
        # built by the per-service client that calls it, never a request's own URL.
        resp = pooled_request(
            method, url, timeout=timeout, verify=verify, retry_dropped=retry_dropped, **kwargs
        )
    except requests.exceptions.ReadTimeout as exc:
        if read_timeout_status is None:
            raise error(f"{service} unreachable at {url} ({exc})", status=503) from exc
        raise error(
            f"{service} was still working after {timeout:.0f}s with no answer ({exc})",
            status=read_timeout_status,
        ) from exc
    except requests.RequestException as exc:
        raise error(f"{service} unreachable at {url} ({exc})", status=503) from exc
    if resp.status_code >= 400:
        raise error(detail(resp, service), status=resp.status_code)
    try:
        return resp.json()
    except ValueError as exc:
        if allow_empty:
            return {}
        raise error(f"{service} returned non-JSON ({exc})") from exc
