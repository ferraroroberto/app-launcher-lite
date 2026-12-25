"""Lite's binding of the vendored hub resolver, ``src/hub_endpoint.py``.

Every hub client asks here. The lookup order, the hub-shape check and the
``unknown`` state are the resolver's. This module only says which hub Lite wants
(the hub-lite, detected when nothing names it) and how detection asks: over the
pooled loopback session, with a breadcrumb when the answer changes.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional, Sequence

import requests

from src import hub_endpoint as resolver
from src.clients import _loopback_http

breadcrumbs = logging.getLogger("launcher.slowreq")

NAME = resolver.LOCAL_LLM_HUB_LITE
HubEndpoint = resolver.HubEndpoint
# The answer before the first probe has ended: unknown, never "no hub".
PENDING = HubEndpoint("", resolver.SOURCE_UNKNOWN, "still looking for a hub on this PC")


def _fetch(url: str, timeout: float) -> tuple[int, object]:
    """The resolver's probe over the pooled session. A redirect is never
    followed: only the address asked may answer as a hub."""
    try:
        resp = _loopback_http.pooled_request(
            "GET", url, timeout=timeout, retry_dropped=False, allow_redirects=False,
        )
    except requests.exceptions.ReadTimeout as exc:
        # The resolver tells "took the connection, no answer" apart by this type.
        raise TimeoutError(str(exc)) from exc
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, None


class Detector(resolver.Detector):
    """The resolver's cached detector, asking the hub-lite's address first."""

    def __init__(
        self, urls: Sequence[str] = resolver.candidates(NAME), clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(urls, fetch=_fetch, clock=clock)

    def _probe(self) -> HubEndpoint:
        # Runs under the resolver's lock, so each change is logged once.
        before, _ = self.cached()
        result = super()._probe()
        if result != before:
            if result.url:
                breadcrumbs.info("✅ local hub found at %s", result.url)
            else:
                breadcrumbs.info("⚠️ local hub unknown: %s", result.reason)
        return result


DETECTOR = Detector()


def resolve(saved: str, *, detector_fn: Optional[Callable[[], HubEndpoint]] = None) -> HubEndpoint:
    """The hub to use: saved, variable, machine file, then detection.

    Blocking when detection is reached and the last probe is old. A caller that
    must not block passes ``detector_fn`` returning a result it already holds.
    """
    return resolver.resolve(saved, name=NAME, detect=True, detector_fn=detector_fn or DETECTOR.detect)


def speech(
    speech_base_url: str, saved_hub_url: str, *, detector_fn: Optional[Callable[[], HubEndpoint]] = None,
) -> HubEndpoint:
    """Where audio goes: the speech base URL when set, else the hub's ``/v1``."""
    return resolver.speech(
        speech_base_url, saved_hub_url, name=NAME, detect=True, detector_fn=detector_fn or DETECTOR.detect,
    )
