"""Streamed dictation: one take's audio held while it records, transcribed as it grows.

The speech endpoint (Settings > Speech to text) answers whole files only, so a
live partial is a fresh transcription of everything heard so far, run whenever
enough new audio has arrived and no other partial for the take is in flight.
The page sends the take as 16 kHz mono 16-bit PCM, which needs no container
decoding here, so it works without ffmpeg. Each chunk carries a sequence
number: a retry of a chunk that already landed is ignored, and a chunk that
never arrived is counted as a gap the finish reports. The finish transcribes
the whole take once more, and that text is the one the composer keeps.

All state lives on the event loop: the routes are ``async`` and the
transcriptions run on a worker pool through the injected ``transcribe``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Tuple

from src.clients.speech_audio import WAV_RATE, pcm_wav

logger = logging.getLogger(__name__)

BYTES_PER_SECOND = WAV_RATE * 2
# A partial transcribes the whole take, so the next one waits for this much new
# audio: a slow backend then covers more speech per partial instead of queueing.
PARTIAL_MIN_NEW_BYTES = int(BYTES_PER_SECOND * 0.8)
# Ten minutes of audio (about 19 MB) per take; more is refused, not held.
MAX_TAKE_BYTES = BYTES_PER_SECOND * 600
# Takes open at once; a page that crashed mid-take leaves one behind until idle.
MAX_TAKES = 8
# A take with no chunk, finish or listener for this long was abandoned.
IDLE_SECONDS = 120.0
# The events stream sends a comment this often so a proxy keeps it open.
KEEPALIVE_SECONDS = 15.0

Transcribe = Callable[[bytes], Awaitable[Dict[str, Any]]]


class StreamError(Exception):
    """A take request that cannot be served, with its HTTP status."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Take:
    take_id: str
    touched: float
    # Where the take's audio goes, settled when it opens so one take never
    # changes endpoint half way.
    target: Any = None
    pcm: bytearray = field(default_factory=bytearray)
    last_seq: int = -1
    gaps: int = 0
    duplicates: int = 0
    partial: Optional["asyncio.Task[None]"] = None
    partial_bytes: int = 0
    last_text: Optional[str] = None
    closed: bool = False
    listeners: List["asyncio.Queue[Tuple[str, Dict[str, Any]]]"] = field(default_factory=list)

    def publish(self, kind: str, payload: Dict[str, Any]) -> None:
        for queue in list(self.listeners):
            queue.put_nowait((kind, payload))


class TakeStore:
    """The streamed takes open on this webapp, by id."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._takes: Dict[str, Take] = {}

    def __len__(self) -> int:
        return len(self._takes)

    def open(self) -> Take:
        self._prune()
        if len(self._takes) >= MAX_TAKES:
            raise StreamError("Too many dictations are streaming at once.", status=429)
        take = Take(take_id=secrets.token_hex(8), touched=self._clock())
        self._takes[take.take_id] = take
        return take

    def get(self, take_id: str) -> Take:
        take = self._takes.get(take_id)
        if take is None or take.closed:
            raise StreamError("Unknown or finished dictation.", status=404)
        take.touched = self._clock()
        return take

    def append(self, take: Take, seq: int, data: bytes) -> Dict[str, Any]:
        """Add chunk ``seq`` of the take: ``{"bytes", "gaps", "duplicate"}``."""
        if len(data) % 2:
            raise StreamError("A chunk must hold whole 16-bit samples.", status=400)
        if seq < 0:
            raise StreamError("seq must be 0 or more.", status=400)
        if seq <= take.last_seq:
            take.duplicates += 1
            return {"bytes": len(take.pcm), "gaps": take.gaps, "duplicate": True}
        if len(take.pcm) + len(data) > MAX_TAKE_BYTES:
            raise StreamError("The take is longer than ten minutes.", status=413)
        if seq > take.last_seq + 1:
            missing = seq - take.last_seq - 1
            take.gaps += missing
            logger.warning("⚠️ streamed take %s: %d chunk(s) before #%d never arrived",
                           take.take_id, missing, seq)
        take.last_seq = seq
        take.pcm.extend(data)
        return {"bytes": len(take.pcm), "gaps": take.gaps, "duplicate": False}

    def drop(self, take: Take) -> None:
        take.closed = True
        self._takes.pop(take.take_id, None)

    def _prune(self) -> None:
        now = self._clock()
        for take in list(self._takes.values()):
            if now - take.touched >= IDLE_SECONDS and not take.listeners:
                logger.info("ℹ️ streamed take %s dropped: idle for %.0f s", take.take_id, now - take.touched)
                self.drop(take)


def kick_partial(take: Take, transcribe: Transcribe) -> None:
    """Start a partial for the take when enough new audio waits and none runs."""
    if take.closed or (take.partial is not None and not take.partial.done()):
        return
    if len(take.pcm) - take.partial_bytes < PARTIAL_MIN_NEW_BYTES:
        return
    take.partial_bytes = len(take.pcm)
    take.partial = asyncio.create_task(_run_partial(take, bytes(take.pcm), transcribe))


async def _run_partial(take: Take, pcm: bytes, transcribe: Transcribe) -> None:
    try:
        result = await transcribe(pcm_wav(pcm))
    except Exception as exc:  # a failed partial only delays the text; the finish decides
        logger.warning("⚠️ streamed take %s: a partial failed (%s)", take.take_id, exc)
        return
    if take.closed:
        return
    take.last_text = str(result.get("transcript") or "")
    take.publish("partial", {"transcript": take.last_text})


async def finish(store: TakeStore, take: Take, transcribe: Transcribe) -> Dict[str, Any]:
    """Transcribe the whole take, tell its listeners, and forget it:
    ``{"transcript", "silent", "gaps", "seconds"}``."""
    store.drop(take)
    seconds = round(len(take.pcm) / BYTES_PER_SECOND, 2)
    try:
        if take.pcm:
            result = await transcribe(pcm_wav(bytes(take.pcm)))
        else:
            result = {"transcript": "", "silent": True}
    except Exception:
        take.publish("final", {"failed": True})
        raise
    out = {"transcript": result.get("transcript", ""), "silent": bool(result.get("silent")),
           "gaps": take.gaps, "seconds": seconds}
    logger.info("ℹ️ streamed take %s finished: %.1f s of audio, %d gap(s), %d duplicate chunk(s)",
                take.take_id, seconds, take.gaps, take.duplicates)
    take.publish("final", out)
    return out


def encode_sse(kind: str, payload: Dict[str, Any]) -> str:
    return f"event: {kind}\ndata: {json.dumps(payload)}\n\n"


async def events(take: Take, disconnected: Callable[[], Awaitable[bool]]) -> AsyncIterator[str]:
    """The take's partials as Server-Sent Events, ending with ``final``."""
    queue: "asyncio.Queue[Tuple[str, Dict[str, Any]]]" = asyncio.Queue()
    take.listeners.append(queue)
    try:
        # A comment first, so a proxy that buffers until the first byte flushes.
        yield ":ok\n\n"
        if take.last_text is not None:
            yield encode_sse("partial", {"transcript": take.last_text})
        while True:
            try:
                kind, payload = await asyncio.wait_for(queue.get(), KEEPALIVE_SECONDS)
            except asyncio.TimeoutError:
                if take.closed or await disconnected():
                    return
                yield ": keepalive\n\n"
                continue
            yield encode_sse(kind, payload)
            if kind == "final":
                return
    finally:
        if queue in take.listeners:
            take.listeners.remove(queue)
