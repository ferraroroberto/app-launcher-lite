"""Speech to text: the dictation upload proxy and the Settings connection test.

Every record button posts its take to ``/api/transcribe``; the webapp forwards
it to the OpenAI-shaped endpoint set in Settings > Speech to text (with none
set, the local hub's, ``src/clients/hub_endpoint.py``), converted
to 16 kHz mono WAV when it arrives in another shape (``speech_audio``). With the
switch off the route answers 503 and no record button is shown.

Beside that upload, each take is also streamed to ``/api/transcribe/recordings``
while it is recorded (``src/recordings.py``), so a crashed page or a failed
transcription leaves the audio on disk for Settings to replay and transcribe
again. Those routes sit under ``/api/transcribe/`` to share its passkey gate.

When the endpoint is a local hub (``speech_client.streams``), the page streams
the take instead to ``/api/transcribe/sessions``, and partial transcripts come
back over Server-Sent Events while the owner speaks (``src/speech/stream.py``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Body, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.webapp.route_pools import SERVICE_CALLS, run_on
from app.webapp.routers._helpers import audit_off_loop, client_ip
from src import audit, recordings
from src.clients import hub_endpoint
from src.clients import speech as speech_client
from src.safe_files.safe_body import limited_body, limited_upload
from src.speech import stream as speech_stream
from src.webapp_config import WebappConfig

#: The largest recording a page sends: hours of compressed speech.
MAX_AUDIO_BYTES = 200 * 1024 * 1024

logger = logging.getLogger(__name__)
router = APIRouter()


@dataclass(frozen=True)
class _Target:
    """Where one request's audio goes, and what is sent along."""

    base_url: str
    model: str
    api_key: str


def _enabled(request: Request) -> WebappConfig:
    """The live config when dictation is on, else a 503."""
    cfg: WebappConfig = request.app.state.webapp_config
    if not cfg.speech_enabled:
        raise HTTPException(status_code=503, detail="speech to text is off in Settings")
    return cfg


async def _target(cfg: WebappConfig, *, status: int = 503) -> _Target:
    """The endpoint to send audio to, else an error naming why there is none."""
    found = await run_on(SERVICE_CALLS, hub_endpoint.speech, cfg.speech_base_url, cfg.llm_hub_url)
    if not found.url:
        raise HTTPException(
            status_code=status, detail=f"No speech endpoint: no base URL is set and {found.reason}.",
        )
    # The key belongs to the endpoint the owner typed, never to a hub standing in.
    return _Target(found.url, cfg.speech_model, cfg.speech_api_key if cfg.speech_base_url else "")


@router.post("/api/transcribe")
async def transcribe(request: Request, file: UploadFile = File(...)) -> Dict[str, Any]:
    """Transcribe one dictation take; the transcript lands in the composer for review."""
    cfg = _enabled(request)
    content = await limited_upload(file, MAX_AUDIO_BYTES)
    if not content:
        raise HTTPException(status_code=400, detail="empty recording")
    target = await _target(cfg)
    try:
        result = await run_on(
            SERVICE_CALLS,
            speech_client.transcribe_upload,
            target.base_url,
            target.model,
            target.api_key,
            file.filename or "recording.webm",
            content,
            file.content_type or "audio/webm",
        )
    except speech_client.SpeechError as exc:
        logger.warning("⚠️ transcription failed (HTTP %s): %s", exc.status, exc)
        raise HTTPException(status_code=exc.status, detail=str(exc))
    await audit_off_loop(
        audit.audit_event,
        "transcribe",
        bytes=len(content),
        silent=bool(result.get("silent")),
        client=client_ip(request),
    )
    return result


def _takes(request: Request) -> speech_stream.TakeStore:
    store = getattr(request.app.state, "speech_takes", None)
    if store is None:
        store = request.app.state.speech_takes = speech_stream.TakeStore()
    return store


def _take(request: Request, take_id: str) -> speech_stream.Take:
    try:
        return _takes(request).get(take_id)
    except speech_stream.StreamError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


def _transcriber(target: _Target) -> speech_stream.Transcribe:
    """One WAV of the take in, ``{"transcript", "silent"}`` out, on the service pool."""
    async def transcribe(wav: bytes) -> Dict[str, Any]:
        return await run_on(
            SERVICE_CALLS, speech_client.transcribe,
            target.base_url, target.model, target.api_key,
            "take.wav", wav, "audio/wav",
        )
    return transcribe


@router.post("/api/transcribe/sessions")
async def stream_open(request: Request) -> Dict[str, Any]:
    """Open a streamed take when the endpoint can transcribe it as it grows,
    else 409 and the page sends the whole take to ``/api/transcribe``.

    Settings > Performance can turn streaming off for a slow PC; a page still
    holding the older config then gets the same 409 and falls back too."""
    cfg = _enabled(request)
    if not cfg.speech_streaming_enabled:
        raise HTTPException(status_code=409, detail="live dictation streaming is off in Settings")
    target = await _target(cfg)
    if not await run_on(SERVICE_CALLS, speech_client.streams, target.base_url, target.api_key):
        raise HTTPException(status_code=409, detail="the speech endpoint does not stream")
    try:
        take = _takes(request).open()
    except speech_stream.StreamError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    take.target = target
    logger.info("ℹ️ streamed take %s opened", take.take_id)
    return {"session_id": take.take_id, "format": "pcm_s16le", "rate": speech_stream.WAV_RATE}


@router.post("/api/transcribe/sessions/{take_id}/chunk")
async def stream_chunk(request: Request, take_id: str, seq: int) -> Dict[str, Any]:
    """Append chunk ``seq`` of the take's PCM; a partial follows when due."""
    _enabled(request)
    take = _take(request, take_id)
    data = await limited_body(request, MAX_AUDIO_BYTES)
    try:
        result = _takes(request).append(take, seq, data)
    except speech_stream.StreamError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    speech_stream.kick_partial(take, _transcriber(take.target))
    return result


@router.get("/api/transcribe/sessions/{take_id}/events")
async def stream_events(request: Request, take_id: str) -> StreamingResponse:
    """The take's partial transcripts as Server-Sent Events. ``EventSource``
    sends no headers, so the gates read the bearer and passkey from the query."""
    take = _take(request, take_id)
    return StreamingResponse(
        speech_stream.events(take, request.is_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/transcribe/sessions/{take_id}/finish")
async def stream_finish(request: Request, take_id: str) -> Dict[str, Any]:
    """Transcribe the whole take once more; that text is the one the composer keeps."""
    _enabled(request)
    take = _take(request, take_id)
    try:
        result = await speech_stream.finish(_takes(request), take, _transcriber(take.target))
    except speech_client.SpeechError as exc:
        logger.warning("⚠️ streamed transcription failed (HTTP %s): %s", exc.status, exc)
        raise HTTPException(status_code=exc.status, detail=str(exc))
    await audit_off_loop(
        audit.audit_event, "transcribe", bytes=len(take.pcm), silent=result["silent"],
        client=client_ip(request), streamed=True, gaps=result["gaps"],
    )
    return result


@router.post("/api/speech/test")
async def speech_test(request: Request) -> Dict[str, Any]:
    """Probe the saved endpoint with a short test recording: ``{"state", "detail"}``,
    the state one of transcribes, refuses_audio, reachable, refused or unknown.

    Reads only the saved settings, never a URL from the request, so this route
    cannot be pointed at an arbitrary host.
    """
    target = await _target(request.app.state.webapp_config, status=400)
    return await run_on(
        SERVICE_CALLS,
        speech_client.check_connection, target.base_url, target.model, target.api_key
    )


def _keep_hours(request: Request) -> Optional[int]:
    """Settings' keep window; ``None`` while the settings file cannot be read."""
    cfg: WebappConfig = request.app.state.webapp_config
    if cfg.load_error:
        logger.warning(
            "⚠️ new take kept, no older recording pruned: the keep window is "
            "unknown (%s)", cfg.load_error,
        )
        return None
    return cfg.speech_keep_recordings_hours


def _http(exc: recordings.RecordingError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


@router.post("/api/transcribe/recordings")
def recording_create(request: Request, body: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    """Start keeping a take on disk: ``{"id"}``, ``null`` while the setting is 0."""
    _enabled(request)
    mime = str((body or {}).get("mime") or "audio/webm")
    return {"id": recordings.create(mime, _keep_hours(request))}


@router.post("/api/transcribe/recordings/{take_id}/chunk")
def recording_chunk(
    take_id: str, ms: int = 0, data: bytes = Body(..., media_type="application/octet-stream"),
) -> Dict[str, Any]:
    """Append one recorder chunk as it came, never re-encoded."""
    if not data:
        raise HTTPException(status_code=400, detail="empty chunk")
    try:
        return {"bytes": recordings.append(take_id, data, ms)}
    except recordings.RecordingError as exc:
        raise _http(exc)


@router.post("/api/transcribe/recordings/{take_id}/wav")
def recording_wav(
    take_id: str, data: bytes = Body(..., media_type="application/octet-stream"),
) -> Dict[str, Any]:
    """Keep the browser's own WAV of the take in place of the recorder's copy."""
    if not data:
        raise HTTPException(status_code=400, detail="empty recording")
    try:
        return {"bytes": recordings.replace_with_wav(take_id, data)}
    except recordings.RecordingError as exc:
        raise _http(exc)


@router.post("/api/transcribe/recordings/{take_id}/finish")
def recording_finish(take_id: str, body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """Record how the take ended: ``{"status": stopped|transcribed|failed, "error",
    "note"}``, the note being why the browser could not convert it to WAV (``""`` if it did)."""
    try:
        recordings.set_status(
            take_id, str(body.get("status", "")), str(body.get("error") or ""),
            str(body.get("note") or ""),
        )
    except recordings.RecordingError as exc:
        raise _http(exc)
    return {"ok": True}


@router.get("/api/transcribe/recordings")
def recording_list() -> Dict[str, Any]:
    """Settings > Speech to text's Recent recordings, newest first."""
    return {"recordings": recordings.list_takes()}


@router.get("/api/transcribe/recordings/{take_id}/audio")
def recording_audio(take_id: str) -> FileResponse:
    """The take's audio as recorded, for the Settings player."""
    try:
        path = recordings.audio_path(take_id)
        mime = recordings.mime_of(take_id)
    except recordings.RecordingError as exc:
        raise _http(exc)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="no audio saved for this recording")
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "no-store"})


def _transcribe_kept(
    target: _Target, take_id: str, converted: Optional[bytes] = None,
) -> Tuple[Dict[str, Any], int]:
    """Send a kept take to the speech endpoint and record the outcome on it.

    ``converted`` is the take as the browser's own 16 kHz mono WAV, which needs
    no ffmpeg here; without it the stored recording goes as it was kept and the
    server converts it if it can.
    """
    try:
        path = recordings.audio_path(take_id)
        mime = recordings.mime_of(take_id)
    except recordings.RecordingError as exc:
        raise _http(exc)
    if converted:
        name, mime, content = "recording.wav", "audio/wav", converted
    else:
        name, content = path.name, path.read_bytes() if path.is_file() else b""
    if not content:
        raise HTTPException(status_code=400, detail="empty recording")
    try:
        result = speech_client.transcribe_upload(
            target.base_url, target.model, target.api_key,
            name, content, mime,
        )
    except speech_client.SpeechError as exc:
        logger.warning("⚠️ kept recording transcription failed (HTTP %s)", exc.status)
        recordings.set_status(take_id, recordings.STATUS_FAILED, str(exc))
        raise HTTPException(status_code=exc.status, detail=str(exc))
    recordings.set_status(take_id, recordings.STATUS_TRANSCRIBED)
    return result, len(content)


@router.post("/api/transcribe/recordings/{take_id}/transcribe")
async def recording_transcribe(
    request: Request, take_id: str, file: Optional[UploadFile] = File(default=None),
) -> Dict[str, Any]:
    """Transcribe a kept take again, on the worker pool the sync routes share.

    Settings converts the take to WAV in the browser and uploads it as ``file``;
    a body-less call sends the stored recording, which the server converts.
    """
    target = await _target(_enabled(request))
    converted = await limited_upload(file, MAX_AUDIO_BYTES) if file else None
    result, size = await run_in_threadpool(_transcribe_kept, target, take_id, converted)
    await audit_off_loop(
        audit.audit_event, "transcribe", bytes=size, silent=bool(result.get("silent")),
        client=client_ip(request), kept=True,
    )
    return result
