"""Thin HTTP client for the local-llm-hub chat endpoint.

:func:`src.notifications.summarise_failure` asks the hub for a one-line root
cause of a failed Job run through the hub's OpenAI-shape
``POST /v1/chat/completions``; :mod:`src.board.proof.proof_judge` asks it about a
proof's screenshots through the Anthropic-shape ``POST /v1/messages``, the
only route that carries images. Both are non-streaming. The hub binds loopback
and serves plain HTTP, and the call is a blocking ``requests`` round-trip.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from src.clients import _loopback_http

logger = logging.getLogger(__name__)

# Cheap, fast model for a short summary. Must be the hyphenated, versioned hub
# id: the hub does exact-match routing, no alias table.
DEFAULT_MODEL = "claude-haiku-4-5"

# A summary is a short generation, but allow headroom for a cold model loading
# on the first call after the hub boots.
_SUMMARIZE_TIMEOUT = 60.0

# Names this app to the hub on every call, so the hub's request log can say who
# sent what: ``app-launcher-lite/<feature>``.
CLIENT_ID_HEADER = "X-Client-Id"
_APP_ID = "app-launcher-lite"

# The model list is read at most this often per hub; a failed read is never cached.
_MODELS_TTL = 60.0
_MODELS_TIMEOUT = 5.0
# A backend that only transcribes audio: its names are not chat models.
_NON_CHAT_BACKENDS = frozenset({"whisper"})


class LlmError(_loopback_http.LoopbackError):
    """Raised when the local-llm-hub chat endpoint is unreachable or errors."""


class LlmSkipped(LlmError):
    """No request was sent: the hub serves no model this feature can use."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status=424)


def client_headers(feature: str) -> Dict[str, str]:
    """The caller identity the hub logs for ``feature``."""
    return {CLIENT_ID_HEADER: f"{_APP_ID}/{feature}"}


_noted_lock = threading.Lock()
_noted: Set[Tuple[str, str]] = set()


def _log_once(feature: str, message: str) -> None:
    """Warn the first time ``feature`` meets ``message``; later repeats are debug lines."""
    with _noted_lock:
        first = (feature, message) not in _noted
        _noted.add((feature, message))
    logger.log(logging.WARNING if first else logging.DEBUG, "⚠️ hub client %s: %s", feature, message)


def _models_url(base_url: str) -> str:
    return f"{base_url.rstrip('/')}/v1/models"


_models_lock = threading.Lock()
_models_cache: Dict[str, Tuple[float, Optional[List[str]]]] = {}


def served_chat_models(base_url: str, feature: str, *, now: Optional[float] = None) -> Optional[List[str]]:
    """The chat model ids the hub lists, in its order; ``None`` when it gave no usable list.

    ``None`` is *not confirmed*, not "none served": the caller then sends its
    model as before. Raises :class:`LlmError` (503) when the hub is unreachable.
    """
    stamp = time.monotonic() if now is None else now
    with _models_lock:
        hit = _models_cache.get(base_url)
    if hit is not None and stamp - hit[0] < _MODELS_TTL:
        return hit[1]
    try:
        body = _loopback_http.request(
            "GET", _models_url(base_url), error=LlmError, service="local-llm-hub", timeout=_MODELS_TIMEOUT,
            headers=client_headers(feature),
        )
    except LlmError as exc:
        if exc.status == 503:
            raise
        # The hub answered but has no model list to read (an HTTP error): not confirmed.
        logger.debug("hub model list unreadable (HTTP %s): %s", exc.status, exc)
        return None
    rows = body.get("data") if isinstance(body, dict) else None
    ids: Optional[List[str]] = None
    if isinstance(rows, list) and rows:
        ids = [
            str(r["id"]) for r in rows
            if isinstance(r, dict) and r.get("id") and str(r.get("backend") or "") not in _NON_CHAT_BACKENDS
        ]
    with _models_lock:
        _models_cache[base_url] = (stamp, ids)
    return ids


def choose_model(
    base_url: str, feature: str, *, configured: str = "", preferred: str = DEFAULT_MODEL, need_images: bool = False,
) -> str:
    """The model ``feature`` sends: ``configured``, else ``preferred``, else any served chat model.

    ``need_images`` allows only ``preferred`` (the one id known to read images).
    Raises :class:`LlmSkipped`, after one warning naming the feature, when
    nothing served fits. A hub that lists no usable models gets ``configured`` or ``preferred`` as before.
    """
    configured = (configured or "").strip()
    wanted = configured or preferred
    served = served_chat_models(base_url, feature)
    if served is None or wanted in served:
        return wanted
    if configured:
        reason = f"the configured model {configured!r} is not served by the hub"
    elif need_images or not served:
        reason = f"the hub serves no model for it (wants {preferred!r}; serves {', '.join(served) or 'no chat model'})"
    else:
        return served[0]
    _log_once(feature, f"call skipped, {reason}")
    raise LlmSkipped(reason)


def _note_refusal(feature: str, exc: LlmError) -> None:
    """Log a 400/404 answer with the hub's reason once per feature (a bad model id lands here)."""
    if exc.status in (400, 404):
        _log_once(feature, f"the hub refused the call (HTTP {exc.status}): {exc}")


def chat_url(base_url: str) -> str:
    """Upstream OpenAI-shape chat endpoint for ``POST /v1/chat/completions``."""
    return f"{base_url.rstrip('/')}/v1/chat/completions"


def build_summary_payload(
    text: str,
    system_prompt: str,
    *,
    model: Optional[str] = None,
    max_tokens: Optional[int] = None,
) -> Dict[str, Any]:
    """Build the chat-completions body that asks ``system_prompt`` about ``text``."""
    payload: Dict[str, Any] = {
        "model": model or DEFAULT_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text},
        ],
        "stream": False,
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    return payload


def _extract_content(body: Any) -> str:
    """Pull the assistant message text out of an OpenAI-shape completion.

    Returns ``""`` for any unexpected shape so the caller can raise a clean
    error rather than leaking a KeyError. Handles both a plain
    string ``content`` and the list-of-parts form some backends return.
    """
    try:
        message = body["choices"][0]["message"]
        content = message.get("content")
    except (KeyError, IndexError, TypeError):
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            p.get("text", "")
            for p in content
            if isinstance(p, dict) and p.get("type") in (None, "text")
        ]
        return " ".join(t for t in parts if t).strip()
    return ""


def summarize(
    base_url: str,
    text: str,
    system_prompt: str,
    *,
    feature: str,
    model: Optional[str] = None,
    max_tokens: Optional[int] = None,
    timeout: float = _SUMMARIZE_TIMEOUT,
) -> str:
    """Return the hub's short answer to ``system_prompt`` about ``text``.

    ``feature`` names the caller to the hub. ``model`` is the configured model
    (empty: Haiku when served, else a served chat model, see :func:`choose_model`).
    Raises :class:`LlmSkipped` when the hub serves nothing fitting,
    :class:`LlmError` (status 503) when it is unreachable, the upstream status
    when it answers ``>= 400``, or 502 when it returns an unparseable / empty
    completion.
    """
    chosen = choose_model(base_url, feature, configured=model or "")
    try:
        body = _loopback_http.request(
            "POST",
            chat_url(base_url),
            error=LlmError,
            service="local-llm-hub",
            timeout=timeout,
            json=build_summary_payload(text, system_prompt, model=chosen, max_tokens=max_tokens),
            headers=client_headers(feature),
            allow_empty=False,
        )
    except LlmError as exc:
        _note_refusal(feature, exc)
        raise
    summary = _extract_content(body)
    if not summary:
        raise LlmError("local-llm-hub returned an empty summary")
    return summary


def messages_url(base_url: str) -> str:
    """Upstream Anthropic-shape endpoint for ``POST /v1/messages``."""
    return f"{base_url.rstrip('/')}/v1/messages"


def ask_with_images(
    base_url: str,
    model: str,
    system_prompt: str,
    text: str,
    png_images: List[str],
    *,
    feature: str,
    max_tokens: int,
    timeout: float,
) -> str:
    """Ask the hub one question about ``text`` and some PNG screenshots; returns the reply text.

    The hub reads images only on its Anthropic-shape ``/v1/messages`` route
    (the OpenAI shape drops ``image_url`` parts on the way to Claude), so this
    call takes that route. ``png_images`` are base64 PNG payloads, without a
    ``data:`` prefix. ``model`` is the image-reading id the hub must serve, else
    :class:`LlmSkipped`. Raises :class:`LlmError` as :func:`summarize` does.
    """
    model = choose_model(base_url, feature, preferred=model, need_images=True)
    content: List[Dict[str, Any]] = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}
        for data in png_images
    ]
    content.append({"type": "text", "text": text})
    try:
        body = _loopback_http.request(
            "POST",
            messages_url(base_url),
            error=LlmError,
            service="local-llm-hub",
            timeout=timeout,
            json={
                "model": model,
                "max_tokens": max_tokens,
                "system": system_prompt,
                "messages": [{"role": "user", "content": content}],
            },
            headers=client_headers(feature),
            allow_empty=False,
        )
    except LlmError as exc:
        _note_refusal(feature, exc)
        raise
    blocks = body.get("content") if isinstance(body, dict) else None
    reply = " ".join(
        str(b.get("text") or "") for b in blocks or [] if isinstance(b, dict) and b.get("type") == "text"
    ).strip()
    if not reply:
        raise LlmError("local-llm-hub returned an empty reply")
    return reply
