"""Whether folder-explorer's service API can serve the owner's email, read live.

Settings > Email lets the chief work the Inbox through folder-explorer, which owns every
email and Outlook access on this PC. Lite only reads that app's status
(``GET /api/v1/search/status``); it holds no Outlook code and no copy of its code.

The answer is one of four states, and a probe that cannot establish a fact is its own
state, never ``available``:

* ``off``: the switch is off; nothing is probed.
* ``available``: folder-explorer answered and its email part is ``ok``.
* ``not-answering``: no connection, no timely answer, or an answer that is not
  folder-explorer's status.
* ``not-set-up``: it answered, and its email part is not ``ok`` (not configured,
  indexing or an error), with its own reason.

Only the state, a reason and the address that answered leave this module: a status
answer carries counts and states, never mail text.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import requests

from src import app_config
from src.clients import _loopback_http

logger = logging.getLogger(__name__)

STATE_OFF = "off"
STATE_AVAILABLE = "available"
STATE_NOT_ANSWERING = "not-answering"
STATE_NOT_SET_UP = "not-set-up"

STATUS_PATH = "/api/v1/search/status"
# Folder-explorer answers from its index in milliseconds; past this it is down or wedged.
_TIMEOUT = 2.0
# A reason is one line in a sheet row; this only keeps a surprising payload from filling it.
_MAX_REASON = 240


def candidates(port: int) -> tuple[str, ...]:
    """The addresses to try, in order: plain HTTP, then HTTPS (remote access on)."""
    return (f"http://127.0.0.1:{port}", f"https://127.0.0.1:{port}")


def _status(enabled: bool, state: str, reason: Optional[str], base_url: Optional[str]) -> Dict[str, Any]:
    return {"enabled": enabled, "state": state, "reason": reason, "base_url": base_url}


def _read(base_url: str) -> Optional[requests.Response]:
    """One status request; None when nothing answered at this address."""
    try:
        # security-exempt: a 127.0.0.1 GET of folder-explorer's status with no credential; its
        # certificate names the tailnet host, so it does not verify for that address.
        return _loopback_http.pooled_request(
            "GET", base_url + STATUS_PATH, timeout=_TIMEOUT, verify=False,
            retry_dropped=False, allow_redirects=False,
        )
    except requests.RequestException as exc:
        logger.info("ℹ️ folder-explorer status not read at %s (%s)", base_url, type(exc).__name__)
        return None


def _verdict(base_url: str, resp: requests.Response) -> Dict[str, Any]:
    """The state a status answer means; anything that is not its documented shape never reads available."""
    try:
        body = resp.json()
    except ValueError:
        body = None
    emails = body.get("emails") if isinstance(body, dict) else None
    if resp.status_code != 200 or not isinstance(emails, dict) or not isinstance(emails.get("state"), str):
        return _status(True, STATE_NOT_ANSWERING,
                       f"{base_url} answered, but not with folder-explorer's status "
                       f"(HTTP {resp.status_code}).", base_url)
    if emails["state"] == "ok":
        return _status(True, STATE_AVAILABLE, None, base_url)
    why = emails.get("reason")
    reason = why.strip()[:_MAX_REASON] if isinstance(why, str) and why.strip() else \
        f"its email part reads {emails['state']}"
    return _status(True, STATE_NOT_SET_UP, reason, base_url)


def read_status(enabled: bool, port: Optional[int] = None) -> Dict[str, Any]:
    """``{enabled, state, reason, base_url}``; blocking, so a route runs it on a pool."""
    if not enabled:
        return _status(False, STATE_OFF, None, None)
    tried = candidates(port if port is not None else app_config.resolve_folder_explorer_port())
    for base_url in tried:
        resp = _read(base_url)
        if resp is not None:
            return _verdict(base_url, resp)
    return _status(True, STATE_NOT_ANSWERING,
                   f"folder-explorer did not answer at {tried[0]} or {tried[1]}; start it, or set "
                   "webapp.folder_explorer_port in config.json.", None)
