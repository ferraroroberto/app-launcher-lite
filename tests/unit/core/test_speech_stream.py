"""Streamed dictation takes (`src.speech_stream`): chunk order, retries, lost
chunks, partials and the finish."""

from __future__ import annotations

import asyncio
import io
import wave

import pytest

from src.speech import stream as speech_stream
from src.speech.stream import BYTES_PER_SECOND, StreamError, TakeStore

SECOND = b"\x10\x00" * (BYTES_PER_SECOND // 2)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _seconds(wav: bytes) -> float:
    with wave.open(io.BytesIO(wav)) as w:
        return w.getnframes() / w.getframerate()


class _Backend:
    """A transcriber that records each WAV and can be held mid-call."""

    def __init__(self) -> None:
        self.calls: list[float] = []
        self.gate: asyncio.Event | None = None
        self.fail = False

    async def __call__(self, wav: bytes) -> dict:
        self.calls.append(_seconds(wav))
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise RuntimeError("backend down")
        return {"transcript": f"{len(self.calls)} heard", "silent": False}


def test_chunks_join_in_order_and_a_retried_chunk_is_not_added_twice():
    store = TakeStore()
    take = store.open()
    assert store.append(take, 0, b"\x01\x00") == {"bytes": 2, "gaps": 0, "duplicate": False}
    assert store.append(take, 1, b"\x02\x00")["bytes"] == 4
    # The client retries a chunk whose answer it never saw, though it landed.
    assert store.append(take, 1, b"\x02\x00") == {"bytes": 4, "gaps": 0, "duplicate": True}
    assert store.append(take, 0, b"\x01\x00")["duplicate"] is True
    assert bytes(take.pcm) == b"\x01\x00\x02\x00"


def test_a_chunk_that_never_arrived_is_counted_as_a_gap():
    store = TakeStore()
    take = store.open()
    store.append(take, 0, b"\x01\x00")
    assert store.append(take, 3, b"\x04\x00") == {"bytes": 4, "gaps": 2, "duplicate": False}
    assert take.gaps == 2


@pytest.mark.parametrize("seq, data, status", [(0, b"\x01", 400), (-1, b"\x01\x00", 400)])
def test_bad_chunks_are_refused(seq, data, status):
    store = TakeStore()
    take = store.open()
    with pytest.raises(StreamError) as err:
        store.append(take, seq, data)
    assert err.value.status == status


def test_a_take_longer_than_the_cap_is_refused(monkeypatch):
    monkeypatch.setattr(speech_stream, "MAX_TAKE_BYTES", 4)
    store = TakeStore()
    take = store.open()
    store.append(take, 0, b"\x01\x00\x02\x00")
    with pytest.raises(StreamError) as err:
        store.append(take, 1, b"\x03\x00")
    assert err.value.status == 413


def test_open_takes_are_capped_and_idle_ones_are_dropped():
    clock = _Clock()
    store = TakeStore(clock)
    takes = [store.open() for _ in range(speech_stream.MAX_TAKES)]
    with pytest.raises(StreamError) as err:
        store.open()
    assert err.value.status == 429
    clock.now = speech_stream.IDLE_SECONDS
    store.open()
    assert len(store) == 1
    with pytest.raises(StreamError) as err:
        store.get(takes[0].take_id)
    assert err.value.status == 404


async def test_one_partial_runs_at_a_time_and_waits_for_new_audio():
    store = TakeStore()
    take = store.open()
    backend = _Backend()
    backend.gate = asyncio.Event()
    store.append(take, 0, SECOND[: len(SECOND) // 2])
    speech_stream.kick_partial(take, backend)
    await asyncio.sleep(0)
    assert backend.calls == []  # half a second is less than a partial needs
    store.append(take, 1, SECOND)
    speech_stream.kick_partial(take, backend)
    await asyncio.sleep(0)
    store.append(take, 2, SECOND)
    speech_stream.kick_partial(take, backend)  # one is in flight: no second call
    await asyncio.sleep(0)
    assert backend.calls == [1.5]
    backend.gate.set()
    await take.partial
    assert take.last_text == "1 heard"
    speech_stream.kick_partial(take, backend)
    await take.partial
    assert backend.calls == [1.5, 2.5]


async def test_events_relay_partials_then_the_final_and_end():
    store = TakeStore()
    take = store.open()
    backend = _Backend()

    async def connected() -> bool:
        return False

    frames: list[str] = []

    async def listen() -> None:
        async for frame in speech_stream.events(take, connected):
            frames.append(frame)

    listener = asyncio.create_task(listen())
    await asyncio.sleep(0)
    store.append(take, 0, SECOND)
    speech_stream.kick_partial(take, backend)
    await take.partial
    result = await speech_stream.finish(store, take, backend)
    await asyncio.wait_for(listener, 1)
    assert frames[0] == ":ok\n\n"
    assert frames[1] == 'event: partial\ndata: {"transcript": "1 heard"}\n\n'
    assert frames[2].startswith("event: final\n")
    assert result == {"transcript": "2 heard", "silent": False, "gaps": 0, "seconds": 1.0}
    with pytest.raises(StreamError):
        store.get(take.take_id)


async def test_a_failed_partial_is_not_fatal_and_a_failed_finish_raises():
    store = TakeStore()
    take = store.open()
    backend = _Backend()
    backend.fail = True
    store.append(take, 0, SECOND)
    speech_stream.kick_partial(take, backend)
    await take.partial
    assert take.last_text is None
    with pytest.raises(RuntimeError):
        await speech_stream.finish(store, take, backend)


async def test_a_take_with_no_audio_finishes_silent_without_a_call():
    store = TakeStore()
    take = store.open()
    backend = _Backend()
    result = await speech_stream.finish(store, take, backend)
    assert result["silent"] is True and backend.calls == []
