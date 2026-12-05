"""Where the local hub is: the saved address, else the hub found on this PC.

Every hub client asks here, so the address is decided in one place. A saved
address (Settings > Local hub, in the ignored config) always wins and is never
probed. With none saved, the well-known hub addresses are asked ``/healthz`` in
order, and only an answer in a hub's shape counts: another service on one of
those ports is not the hub. No hub found is ``unknown`` with the reason, never a
default address.

A probe is one short request per address, made only when someone asks and the
last result is older than :data:`CACHE_SECONDS`; nothing polls on its own.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Optional, Sequence, Tuple

import requests

from src.clients import _loopback_http

breadcrumbs = logging.getLogger("launcher.slowreq")

# Asked in this order when no address is saved: hub-lite first.
CANDIDATES: Tuple[str, ...] = (
    "http://127.0.0.1:8020",  # port-host-exempt: hub-lite's documented address, probed only when nothing is saved
    "http://127.0.0.1:8000",  # port-host-exempt: the other documented hub port, probed only when nothing is saved
)
# What ``/healthz`` names itself on a hub; any other answer is some other service.
HUB_SERVICES = frozenset({"local-llm-hub", "local-llm-hub-lite"})
# A hub on loopback answers ``/healthz`` in milliseconds.
PROBE_TIMEOUT_S = 1.0
# How long one probe result, found or not, is reused.
CACHE_SECONDS = 30.0
# ``off`` stops the probing: a test run or a disposable server must never reach
# the hub that happens to be running on the machine.
ENV_DETECT = "APP_LAUNCHER_LITE_HUB_DETECT"

SOURCE_SAVED = "saved"
SOURCE_DETECTED = "detected"
SOURCE_UNKNOWN = "unknown"


@dataclass(frozen=True)
class HubEndpoint:
    """An address and where it came from; ``url`` is empty only when ``unknown``."""

    url: str
    source: str
    reason: str = ""


def _why_not_a_hub(base_url: str) -> str:
    """Empty when ``base_url`` answers ``/healthz`` as a hub does, else why not."""
    try:
        resp = _loopback_http.pooled_request(
            "GET", f"{base_url}/healthz", timeout=PROBE_TIMEOUT_S,
            retry_dropped=False, allow_redirects=False,
        )
    except requests.exceptions.ReadTimeout:
        return f"took the connection but did not answer in {PROBE_TIMEOUT_S:.0f} s"
    except requests.exceptions.ConnectionError:
        return "nothing answered"
    except requests.RequestException as exc:
        return f"could not be asked ({type(exc).__name__})"
    if resp.status_code != 200:
        return f"answered HTTP {resp.status_code} at /healthz, not a local hub"
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("ok") is True and str(body.get("service")) in HUB_SERVICES:
        return ""
    return "answered, but not as a local hub"


class Detector:
    """The hub found among ``candidates``, each result cached for :data:`CACHE_SECONDS`."""

    def __init__(
        self, candidates: Sequence[str] = CANDIDATES, clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.candidates = tuple(candidates)
        self._clock = clock
        self._lock = threading.Lock()
        self._last: Optional[Tuple[HubEndpoint, float]] = None

    def cached(self) -> Tuple[Optional[HubEndpoint], bool]:
        """The last result (``None`` before the first probe) and whether it is
        still fresh. Never blocks."""
        last = self._last
        if last is None:
            return None, False
        return last[0], self._clock() - last[1] < CACHE_SECONDS

    def detect(self) -> HubEndpoint:
        """The fresh cached result, else a probe. Blocking; one probe at a time."""
        with self._lock:
            found, fresh = self.cached()
            if found is not None and fresh:
                return found
            result = self._probe()
            if result != found:
                if result.url:
                    breadcrumbs.info("✅ local hub found at %s", result.url)
                else:
                    breadcrumbs.info("⚠️ local hub unknown: %s", result.reason)
            self._last = (result, self._clock())
            return result

    def reset(self) -> None:
        with self._lock:
            self._last = None

    def _probe(self) -> HubEndpoint:
        if os.environ.get(ENV_DETECT, "").strip().lower() == "off":
            return HubEndpoint("", SOURCE_UNKNOWN, f"hub detection is off ({ENV_DETECT}=off)")
        misses = []
        for base_url in self.candidates:
            why = _why_not_a_hub(base_url)
            if not why:
                return HubEndpoint(base_url, SOURCE_DETECTED)
            misses.append(f"{base_url} {why}")
        return HubEndpoint("", SOURCE_UNKNOWN, f"no hub found on this PC: {'; '.join(misses)}")


DETECTOR = Detector()


def resolve(saved: str, *, detect: Optional[Callable[[], HubEndpoint]] = None) -> HubEndpoint:
    """The hub to use: ``saved`` when set, else the detected one.

    Blocking when nothing is saved and the last probe is old. A caller that must
    not block passes ``detect`` returning a result it already holds.
    """
    url = (saved or "").strip()
    if url:
        return HubEndpoint(url, SOURCE_SAVED)
    return (detect or DETECTOR.detect)()


def speech(
    speech_base_url: str, saved_hub_url: str, *, detect: Optional[Callable[[], HubEndpoint]] = None,
) -> HubEndpoint:
    """Where audio goes: the speech base URL when set, else the hub's ``/v1``."""
    own = (speech_base_url or "").strip()
    if own:
        return HubEndpoint(own, SOURCE_SAVED)
    hub = resolve(saved_hub_url, detect=detect)
    return replace(hub, url=f"{hub.url.rstrip('/')}/v1") if hub.url else hub
