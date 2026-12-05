/* Streamed dictation, the page side: one take sent as PCM while it records.
 *
 * The server (/api/transcribe/sessions) grants a session only when the speech
 * endpoint is a local hub. The take then goes up as one-second runs of 16 kHz
 * mono 16-bit PCM, each POST numbered so a retry that already landed is not added
 * twice, and partial transcripts come back over Server-Sent Events into the
 * dictated span of the textarea. voice.js owns the take's lifecycle and calls
 * these helpers with its per-mic state `d`.
 */

import { AuthRequiredError, apiRaw, readToken } from '../api.js';
import { readTerminalToken } from '../webauthn.js';
import { toPcm16 } from './voice-pcm.js';

// PCM samples (16 kHz) gathered before a streamed chunk is sent: one second.
const _CHUNK_SAMPLES = 16000;
// A chunk upload that fails (network error or non-2xx) is retried this many
// times in all, backing off _CHUNK_RETRY_MS x attempt, before it is counted
// as lost. Chunks stay in order: the drain waits on each one.
const _CHUNK_ATTEMPTS = 3;
const _CHUNK_RETRY_MS = 500;

// The streaming fields of one mic's state (voice.js newDictationState).
export function newStreamState() {
  return {
    // Streaming state. voiceSession is the server's take id;
    // streaming flips true only once a session is created. The chunk queue
    // drains sequentially so chunks reach the server in order, each POST
    // numbered by chunkSeq so a retried one that already landed is not added
    // twice. pcmPending holds the samples not yet queued as a chunk.
    voiceSession: null,
    streaming: false,
    voiceEvents: null,
    chunkQueue: [],
    chunkSeq: 0,
    pcmPending: [],
    pcmPendingLen: 0,
    // The drain in flight: one promise, settled only once the queue is
    // empty, so /finish can wait for the whole take. Must stay a promise,
    // not a boolean — a boolean lets a second caller (finishStreaming)
    // return at once while the first drain still has chunks queued, so
    // /finish would close the session before the tail of the take is sent.
    drain: null,
    // Chunks that could not be delivered even after retries, this take.
    chunksLost: 0,
    // The dictated span inside the textarea: [dictStart, dictStart+dictLen].
    // Each partial replaces exactly that span, preserving text typed before it.
    dictStart: 0,
    dictLen: 0,
  };
}

// EventSource can't set headers, so the SSE stream carries auth in the
// query string (the gates read query params).
function voiceQuery() {
  const params = new URLSearchParams();
  const bt = readToken();
  if (bt) params.set('token', bt);
  const tt = readTerminalToken();
  if (tt) params.set('tt', tt);
  const q = params.toString();
  return q ? '?' + q : '';
}

// Replace the tracked dictation span with the latest transcript, leaving
// any text the user typed before the span untouched, and keep the caret /
// end in view.
export function renderDictation(d, text) {
  const ta = d.getTextarea();
  ta.setRangeText(text, d.dictStart, d.dictStart + d.dictLen, 'end');
  d.dictLen = text.length;
  d.onRender();
}

export function closeVoiceEvents(d) {
  if (d.voiceEvents) {
    try { d.voiceEvents.close(); } catch (_) { /* best effort */ }
    d.voiceEvents = null;
  }
}

// POST one chunk, retrying a failure. A non-2xx answer must count as a
// failure too: api() throws only on 401, so without this check a 502 from
// a loaded proxy would count as delivered. Resolves true once the server
// accepted the chunk.
async function sendChunk(sid, seq, blob, signal) {
  for (let attempt = 1; attempt <= _CHUNK_ATTEMPTS; attempt++) {
    if (signal.aborted) return false;
    try {
      const res = await apiRaw(
        '/api/transcribe/sessions/' + encodeURIComponent(sid) + '/chunk?seq=' + seq,
        {
          method: 'POST', terminalToken: readTerminalToken(),
          contentType: 'application/octet-stream', body: blob, signal: signal,
        }
      );
      if (res.ok) return true;
      console.warn('dictation: chunk upload answered HTTP ' + res.status +
        ' (attempt ' + attempt + '/' + _CHUNK_ATTEMPTS + ')');
    } catch (exc) {
      if (exc instanceof AuthRequiredError || signal.aborted) return false;
      console.warn('dictation: chunk upload failed (attempt ' + attempt +
        '/' + _CHUNK_ATTEMPTS + ')', exc);
    }
    if (attempt < _CHUNK_ATTEMPTS) {
      await new Promise(function (r) { setTimeout(r, _CHUNK_RETRY_MS * attempt); });
    }
  }
  return false;
}

// Sequentially POST queued audio chunks so they reach the server in order.
// Every caller gets the same promise, which settles only when the queue is
// empty.
//
// Each POST carries everything queued so far, not one chunk: the chunks are
// consecutive runs of PCM, so joined they are still the take, in order. A 1 s
// chunk can take several seconds to upload under load; one chunk per request
// would then fall further behind every second of speech. Batched, a slow
// request simply carries more audio.
export function drainChunks(d) {
  if (!d.drain) {
    const signal = d.takeCtrl.signal;
    d.drain = (async function () {
      try {
        while (d.chunkQueue.length && d.voiceSession && !signal.aborted) {
          const batch = d.chunkQueue.slice();
          const blob = batch.length === 1
            ? batch[0]
            : new Blob(batch, { type: batch[0].type });
          const seq = d.chunkSeq++;
          if (!(await sendChunk(d.voiceSession, seq, blob, signal))) d.chunksLost += batch.length;
          d.chunkQueue.splice(0, batch.length);
        }
      } finally {
        // An aborted drain was already let go by dropFinishing(); clearing
        // d.drain now could drop the next take's.
        if (!signal.aborted) d.drain = null;
      }
    })();
  }
  return d.drain;
}

// Try to open a streamed session. On any failure, or an answer in a shape
// this page does not send, the take stays on the buffered single-shot path.
export async function openStreamSession(d, signal) {
  try {
    const res = await apiRaw('/api/transcribe/sessions', {
      method: 'POST', terminalToken: readTerminalToken(), signal: signal,
    });
    const body = res.ok ? await res.json().catch(function () { return null; }) : null;
    if (body && body.session_id && body.format === 'pcm_s16le') {
      d.voiceSession = body.session_id;
      d.streaming = true;
      console.info('[dictation] streaming this take');
    } else {
      console.info('[dictation] single-shot take: no streamed session (HTTP ' + res.status + ')');
    }
  } catch (exc) {
    console.info('[dictation] single-shot take: the streamed session did not open', (exc && exc.message) || exc);
  }
}

// Gather the capture's samples and queue each full second as a chunk.
export function queuePcm(d, samples) {
  if (!d.streaming) return;
  d.pcmPending.push(samples);
  d.pcmPendingLen += samples.length;
  if (d.pcmPendingLen >= _CHUNK_SAMPLES) flushPcm(d);
}

// Queue whatever samples are pending as one chunk and start the drain.
export function flushPcm(d) {
  if (!d.pcmPendingLen) return;
  const all = new Float32Array(d.pcmPendingLen);
  let at = 0;
  d.pcmPending.forEach(function (c) { all.set(c, at); at += c.length; });
  d.pcmPending = [];
  d.pcmPendingLen = 0;
  if (!d.streaming || !d.voiceSession) return;
  d.chunkQueue.push(new Blob([toPcm16(all).buffer], { type: 'application/octet-stream' }));
  drainChunks(d);
}

// The take cannot stream after all (no PCM capture started): stop listening
// and let the stop handler send the recorder's take in one upload. The server
// drops the unused session once it has been idle.
export function leaveStreaming(d) {
  console.info('[dictation] PCM capture did not start; this take goes single-shot');
  closeVoiceEvents(d);
  d.voiceSession = null;
  d.streaming = false;
  d.chunkQueue = [];
  d.pcmPending = [];
  d.pcmPendingLen = 0;
}

// Anchor the dictation span at the caret (after a separator space when
// the textarea already has trailing content), then stream partials in.
export function startStreamedSpan(d) {
  const ta = d.getTextarea();
  const before = ta.value.slice(0, ta.selectionStart);
  const sep = (before && !/\s$/.test(before)) ? ' ' : '';
  ta.setRangeText(sep, ta.selectionStart, ta.selectionEnd, 'end');
  d.dictStart = ta.selectionStart;
  d.dictLen = 0;
  try {
    d.voiceEvents = new EventSource(
      '/api/transcribe/sessions/' + encodeURIComponent(d.voiceSession) +
        '/events' + voiceQuery()
    );
    d.voiceEvents.addEventListener('partial', function (ev) {
      try {
        const data = JSON.parse(ev.data);
        if (typeof data.transcript === 'string') renderDictation(d, data.transcript);
      } catch (_) { /* ignore a malformed frame */ }
    });
    // `final` also arrives via /finish's return value; closing here is
    // harmless — finish() is the source of truth.
    d.voiceEvents.addEventListener('final', function () { closeVoiceEvents(d); });
  } catch (_) { d.voiceEvents = null; }
}
