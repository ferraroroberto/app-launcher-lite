/* Shared voice dictation — one implementation, every mic.
 *
 * One module, many mics: the compose bar, the Board
 * dispatch bar and the shared composer (terminal, Chat, Board drawer) each mount a
 * `createDictation` instance on their own button + textarea. Each take first
 * asks /api/transcribe/sessions for a streamed session, which the server grants
 * only when the endpoint in Settings > Speech to text is a local hub and
 * Settings > Performance leaves live dictation streaming on. Streamed,
 * the take goes up as 16 kHz mono PCM chunks while it records and partial text
 * arrives over Server-Sent Events; the finish returns the text the textarea
 * keeps. Otherwise, or when the page cannot capture PCM, the take is buffered,
 * converted to 16 kHz mono WAV and POSTed once to /api/transcribe. Recording
 * starts as soon as the mic is granted: the session opens behind it, gets the
 * audio held meanwhile first (shared/voice-take-feed.js), and a take stopped
 * before it opens goes up as the one upload. The
 * transcript always lands in the target textarea for review — never straight
 * into a PTY or a dispatch.
 *
 * A tap while recording stops and transcribes; so does a pause in speech when
 * Settings > Voice turns the auto-stop on (voice-autostop.js). A tap while
 * the stopped take is still transcribing cancels it: its requests are aborted,
 * the button is at rest again at once with "Dictation cancelled", and whatever
 * text is already in the textarea stays. The endpoint has no abort route, so
 * the upload is simply dropped.
 *
 * Beside the upload, a copy of each take goes to disk while it is recorded
 * (shared/voice-keep.js), so a crash or a failed transcription loses no audio.
 * A streamed take whose chunks did not all arrive, or whose finish failed, is
 * sent whole to /api/transcribe instead, so its text never misses words.
 */

import { AuthRequiredError, apiFailToast, apiRawJson, toast } from './api.js';
import { icon } from './_vendored/icons/icons.js';
import { startWorkTimer } from './work-timer.js';
import { state } from './state.js';
import { readTerminalToken } from './webauthn.js';
import { trackFeature } from './settings/feature-track.js';
import { usage } from './usage.js';
import { attachMicNotice } from './_vendored/mic-notice/mic-notice.js';
import { REMOTE_MIC_HINT, inRemoteDesktopSession } from './voice-remote.js';
import { watchForPause } from './voice-autostop.js';
import { keepTake } from './shared/voice-keep.js';
import { abandonPcm, closeQuietly, openPcmContext, startPcmCapture } from './shared/voice-pcm.js';
import {
  closeVoiceEvents, drainChunks, flushPcm, newStreamState, openStreamSession,
  queuePcm, renderDictation, startStreamedSpan,
} from './shared/voice-stream.js';
import { createTakeFeed, createTakeTiming } from './shared/voice-take-feed.js';
import { uploadForm } from './shared/voice-upload.js';
import { perfValue } from './shared/perf-config.js';

// Settings > Performance > Live dictation streaming; on until the config says off.
function streamingAllowed() {
  return perfValue('speech_streaming_enabled', true) !== false;
}

// The mic-button availability gate shared by every dictation mount point
// (compose bar, Board dispatch bar, Board drawer reply): Settings > Speech to
// text must be on with somewhere to send audio (a base URL, or the local hub),
// and the browser must support MediaRecorder.
export function voiceDictationAvailable() {
  const s = state.config && state.config.speech;
  return !!(s && s.enabled && s.endpoint && s.endpoint.url) && !!window.MediaRecorder;
}

// Only one mic can own the microphone at a time — starting a second
// instance while another records is refused, not silently hijacked.
let _activeInstance = null;

// First supported of the recorder MIME ladder. Each take is converted to WAV
// before upload (shared/voice-wav.js), so this container is sent only when
// that conversion fails. mp4 comes first because more backends read it than
// a browser's webm/opus take; iOS Safari only offers mp4 and Chromium offers
// both. webm stays as the fallback for a browser with no mp4 recorder.
export function pickAudioMime() {
  const candidates = [
    'audio/mp4;codecs=mp4a.40.2',
    'audio/mp4',
    'audio/webm;codecs=opus',
    'audio/webm',
  ];
  const MR = window.MediaRecorder;
  if (!MR || !MR.isTypeSupported) return '';
  for (let i = 0; i < candidates.length; i++) {
    if (MR.isTypeSupported(candidates[i])) return candidates[i];
  }
  return '';
}

// One mic's mutable state, threaded through the module-level helpers below.
// The helpers read and write these fields instead of closing over locals, so
// each stays a small function of its own.
function newDictationState(opts) {
  return {
    button: opts.button,
    getTextarea: opts.getTextarea,
    onRender: opts.onRender || function () {},
    onStart: opts.onStart || function () {},
    onTranscript: opts.onTranscript || function () {},
    // Optional element the recorder's input name and no-sound banner render
    // into; without one a silent input is announced by a toast instead.
    noticeEl: opts.noticeEl || null,
    // Stops the live input-level watch of the take in progress, or null.
    levelStop: null,
    // The take's silence auto-stop watch ({ source, stop }), or null when the
    // setting is off or the level cannot be measured.
    pauseWatch: null,
    // The public object createDictation returns; the one-mic-at-a-time mutex
    // compares against it.
    api: null,
    recorder: null,
    recordChunks: [],
    // The take's PCM capture: the audio context opened in the tap, then its capture promise.
    pcm: { ctx: null, start: null },
    // The take's copy on disk (voice-keep.js), from start until its stop.
    keep: null,
    // The take's PCM samples, held until its session opens (shared/voice-take-feed.js);
    // that session while still opening (`{ ctrl }`); the take's step timing.
    feed: createTakeFeed(),
    connect: null,
    timing: null,
    // The live getUserMedia stream, held from the moment it's granted until
    // the recorder's own 'stop' handler releases its tracks. Lets dispose()
    // release the mic even in the narrow window after permission is
    // granted but before the recorder has actually started.
    stream: null,
    // Set by dispose(): the permission prompt and the background session open check
    // this after resuming and bail out instead of proceeding; the 'stop' handler
    // checks it to skip finish/transcribe for a caller that no longer wants this
    // take. Reset at the top of every startRecording(), so a disposed-while-idle
    // instance can record again normally.
    aborted: false,
    // Streaming fields (shared/voice-stream.js).
    ...newStreamState(),
    // True from the moment recording stops until the canonical transcript has
    // settled. A long dictation gives the finalize network round
    // trip a real window to still be in flight when the user taps Send; Send
    // reading+clearing the textarea mid-window raced the late
    // renderDictation() call, which writes into the tracked span with
    // ``setRangeText`` — on an already-cleared textarea that clamps to offset
    // 0, so the final transcript landed unsent instead of Send ever seeing it.
    finishing: false,
    // True from the tap until the recorder is actually capturing: the permission
    // prompt can take a moment, and no feedback then invites a second tap, which
    // would start a second recorder since the mutex above only refuses *another*
    // instance. While arming the button shows an hourglass and toggle() ignores taps.
    arming: false,
    // The button's own accessible label and title, put back when a busy state
    // (arming, or finalizing a take) ends.
    labelHeld: false,
    idleLabel: null,
    idleTitle: '',
    // One take's requests: the session create, the chunk uploads, the
    // finish and the single-shot transcribe all carry this signal, so a cancel
    // or a dispose aborts whatever is still in flight. New per take.
    takeCtrl: null,
    // The finalizing phase in progress, or null: `{ stopTimer }`. A cancel ends
    // it at once and clears this, so the aborted request's own settle, when it
    // comes back later, sees it is no longer current and touches nothing.
    finishOp: null,
    // True from a fallback-run tap until the click iOS may still send for the
    // same touch: that click is swallowed, logged as `mic.late-click`.
    lateClick: false,
  };
}

function holdLabel(d, text) {
  const button = d.button;
  if (!button) return;
  if (!d.labelHeld) {
    d.labelHeld = true;
    d.idleLabel = button.getAttribute('aria-label');
    d.idleTitle = button.title;
  }
  button.setAttribute('aria-busy', 'true');
  button.setAttribute('aria-label', text);
  button.title = text;
}

function releaseLabel(d) {
  const button = d.button;
  if (!button || !d.labelHeld) return;
  d.labelHeld = false;
  button.removeAttribute('aria-busy');
  if (d.idleLabel === null) button.removeAttribute('aria-label');
  else button.setAttribute('aria-label', d.idleLabel);
  button.title = d.idleTitle;
  d.idleLabel = null;
}

// What a tap on the mic would do right now, as the usage log's `data-track`
// control id. The log's click listener reads the attribute when the tap lands,
// before toggle() runs, so the id is kept in step with the state: each tap is
// then logged under what it did. A phone's console is out of reach; the
// server-side log is not. Constant ids only (the usage-log privacy contract):
// nothing about the take is recorded.
function tapState(d) {
  if (d.lateClick) return 'late-click';
  if (d.arming) return 'arming';
  if (d.finishOp) return 'finalizing';
  if (d.recorder && d.recorder.state === 'recording') return 'stop';
  return 'start';
}

function syncTrackId(d) {
  const button = d.button;
  if (!button) return;
  switch (tapState(d)) {
    case 'late-click': button.setAttribute('data-track', 'mic.late-click'); break;
    case 'arming': button.setAttribute('data-track', 'mic.ignored-arming'); break;
    case 'finalizing': button.setAttribute('data-track', 'mic.cancel-finalizing'); break;
    case 'stop': button.setAttribute('data-track', 'mic.stop'); break;
    default: button.setAttribute('data-track', 'mic.start');
  }
}

// A touch that ended on the mic with no click after it. iOS can withhold the
// click (its hover heuristics), and a withheld click reaches neither toggle()
// nor the usage log's click listener, so the tap was lost and the mic needed
// a second one. When no click follows in time the tap is run here instead,
// logged as `mic.no-click` plus what it did.
// iOS fires a click it means to send within tens of ms of touchend; half a
// second is past it yet still reads as one tap.
const _NO_CLICK_MS = 500;
// A click iOS delivers after the fallback already ran belongs to the same
// touch; swallowing clicks this long after touchend keeps it from undoing it.
const _LATE_CLICK_MS = 1500;

// The fallback tap's outcome, one row per tap as the click path logs it.
function trackFallbackTap(d) {
  switch (tapState(d)) {
    case 'arming': usage.track('mic.ignored-arming'); break;
    case 'finalizing': usage.track('mic.cancel-finalizing'); break;
    case 'stop': usage.track('mic.stop'); break;
    default: usage.track('mic.start');
  }
}

function watchWithheldClick(d) {
  const button = d.button;
  let timer = null;
  let lateTimer = null;
  function endLateWindow() {
    clearTimeout(lateTimer);
    lateTimer = null;
    if (!d.lateClick) return;
    d.lateClick = false;
    syncTrackId(d);
  }
  button.addEventListener('pointerup', function (ev) {
    if (ev.pointerType !== 'touch' || button.disabled) return;
    // A touch pointer stays captured by the button, so a finger that slid off
    // still ends here; no click is due then.
    const hit = document.elementFromPoint(ev.clientX, ev.clientY);
    if (!hit || !button.contains(hit)) return;
    clearTimeout(timer);
    timer = setTimeout(function () {
      timer = null;
      // The composer may have closed or locked the mic in the meantime.
      if (button.disabled || !button.isConnected) return;
      console.info('[dictation] the touch ended on the mic but the browser sent no click: running the tap');
      usage.track('mic.no-click');
      trackFallbackTap(d);
      d.lateClick = true;
      syncTrackId(d);
      lateTimer = setTimeout(endLateWindow, _LATE_CLICK_MS - _NO_CLICK_MS);
      toggleDictation(d);
    }, _NO_CLICK_MS);
  });
  // Registered before any caller's click handler, so it runs first.
  button.addEventListener('click', function (ev) {
    clearTimeout(timer);
    timer = null;
    if (!d.lateClick) return;
    endLateWindow();
    console.info('[dictation] late click ignored: the fallback already ran this tap');
    ev.stopImmediatePropagation();
  }, true);
}

function setArmingUI(d) {
  const button = d.button;
  d.arming = true;
  syncTrackId(d);
  if (!button) return;
  holdLabel(d, 'Starting…');
  button.classList.add('arming');
  button.innerHTML = icon('hourglass');
}

function setRecordingUI(d, on) {
  const button = d.button;
  d.arming = false;
  syncTrackId(d);
  if (!button) return;
  if (button.classList.contains('arming')) {
    button.classList.remove('arming');
    releaseLabel(d);
  }
  button.classList.toggle('recording', on);
  button.setAttribute('aria-pressed', on ? 'true' : 'false');
  button.innerHTML = on ? icon('square') : icon('mic');
  button.title = on ? 'Stop recording' : 'Dictate (voice to text)';
}

// A take put text in the textarea: one feature use, and the owner's hook.
function dictationLanded(d) {
  trackFeature('feat.dictation');
  d.onTranscript();
}

// The microphone stream, or null when the permission was refused or
// dispose() ran while the prompt was up (nothing else was claimed yet).
async function acquireStream(d) {
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (exc) {
    _activeInstance = null;
    setRecordingUI(d, false);
    // No device at all is what a Remote Desktop session without a redirected
    // mic reports; any other refusal (permission, in use) keeps its own text.
    if (exc && exc.name === 'NotFoundError' && (await inRemoteDesktopSession())) {
      toast(REMOTE_MIC_HINT, 'error', { ms: 9000 });
    } else {
      apiFailToast('Microphone unavailable', exc);
    }
    return null;
  }
  if (d.aborted) {
    // dispose() ran while the permission prompt was up — release
    // immediately, nothing else was ever claimed.
    stream.getTracks().forEach(function (tr) { tr.stop(); });
    _activeInstance = null;
    setRecordingUI(d, false);
    return null;
  }
  d.stream = stream;
  return stream;
}

// False when the recorder could not be built; the mic is released then.
function createRecorder(d, stream, mime) {
  try {
    d.recorder = mime
      ? new MediaRecorder(stream, { mimeType: mime })
      : new MediaRecorder(stream);
  } catch (exc) {
    _activeInstance = null;
    d.stream = null;
    stream.getTracks().forEach(function (tr) { tr.stop(); });
    setRecordingUI(d, false);
    apiFailToast('Recorder failed', exc);
    return false;
  }
  return true;
}

// The recorder's input line ("Mic: AirPods"), the live level strip and, when the
// input carries no sound, the warning under them are the vendored mic-notice,
// mounted in d.noticeEl. With none mounted it runs in a detached container
// (the reader still serves the verdict) and only the warning's news survives,
// as a toast. One reader on the stream the recorder already holds flags a dead
// route within seconds, not at finish.
function watchTakeLevel(d, stream) {
  d.levelStop = attachMicNotice(d.noticeEl || document.createElement('div'), stream, {
    source: d.pauseWatch ? d.pauseWatch.source : undefined,
    onSilent: function (text) {
      console.info('[dictation] no sound from the input after the first seconds');
      if (!d.noticeEl) toast(text, 'error', { icon: 'mic' });
      try { if (navigator.vibrate) navigator.vibrate([200, 100, 200]); } catch (_) { /* no haptic */ }
    },
  });
}

function clearInputNotice(d) {
  if (d.levelStop) { d.levelStop(); d.levelStop = null; }
  if (d.pauseWatch) { d.pauseWatch.stop(); d.pauseWatch = null; }
}

// Settings > Voice: the quiet that ends a take, in ms; 0 when it is off.
function autoStopMs() {
  const seconds = state.config && state.config.dictation_auto_stop_seconds;
  return typeof seconds === 'number' && seconds > 0 ? seconds * 1000 : 0;
}

// Start the take's pause watch when the setting is on. A short buzz on the
// stop tells a phone user the mic let go without looking at it.
function watchTakePause(d, stream) {
  const pauseMs = autoStopMs();
  if (!pauseMs) return;
  d.pauseWatch = watchForPause(stream, pauseMs, function () {
    if (!(d.recorder && d.recorder.state === 'recording')) return;
    console.info('[dictation] auto-stop: ' + pauseMs / 1000 + ' s of quiet after speech');
    usage.track('mic.auto-stop');
    try { if (navigator.vibrate) navigator.vibrate(60); } catch (_) { /* no haptic */ }
    stopRecording(d);
  });
  if (!d.pauseWatch) console.info('[dictation] auto-stop off for this take: the input level cannot be measured');
}

// Releases the take's audio context when no capture will use it.
function dropPcm(d) { closeQuietly(d.pcm.ctx); d.pcm.ctx = null; }

// Opens the take's streamed session while it already records, never on the
// tap's path. Once open, the PCM samples the feed held since the take began go
// up first, in order, then each new run. A stop, cancel or dispose before then
// ends this op and the take goes up as one upload; so does a take whose PCM
// capture never started. The endpoint has no abort route, so a session that
// opened too late is left for the server to drop once it has been idle.
async function connectTake(d) {
  const op = { ctrl: new AbortController() };
  d.connect = op;
  d.takeCtrl.signal.addEventListener('abort', function () { op.ctrl.abort(); }, { once: true });
  const live = function () { return d.connect === op && !d.aborted; };
  const sid = await openStreamSession(op.ctrl.signal);
  if (!live()) return;
  const capture = sid ? await d.pcm.start.catch(function () { return null; }) : null;
  if (!live()) return;
  d.connect = null;
  if (!capture) {
    d.feed.take();
    if (sid) console.info('[dictation] PCM capture did not start; this take goes single-shot');
    if (d.timing) d.timing.mark('session', 'none, single upload');
    return;
  }
  d.voiceSession = sid;
  d.streaming = true;
  console.info('[dictation] streaming this take');
  if (d.timing) d.timing.mark('session', 'streamed as PCM');
  startStreamedSpan(d);
  d.feed.connect(function (samples) { queuePcm(d, samples); });
}

// Ends a background session open the take no longer waits for.
function dropConnect(d) {
  if (!d.connect) return;
  d.connect.ctrl.abort();
  d.connect = null;
}

function handleRecorderStop(d, stream, mime) {
  const keep = d.keep;
  d.keep = null;
  const pcm = d.pcm.start;
  d.pcm.start = null;
  if (d.connect && d.timing) d.timing.mark('session', 'still opening at the stop, single upload');
  dropConnect(d);
  d.feed.take();
  if (d.timing) { console.info(d.timing.line()); d.timing = null; }
  if (keep) keep.stop();
  clearInputNotice(d);
  stream.getTracks().forEach(function (tr) { tr.stop(); });
  setRecordingUI(d, false);
  _activeInstance = null;
  d.stream = null;
  if (d.aborted) {
    // dispose() force-stopped an active recording — the mic is
    // already released above; skip finish/transcribe entirely, this
    // take is abandoned, not just paused.
    d.recordChunks = [];
    d.recorder = null;
    closeVoiceEvents(d);
    d.voiceSession = null;
    d.streaming = false;
    abandonPcm(pcm);
    if (keep) keep.end('stopped');
    return;
  }
  if (d.streaming) {
    finishStreaming(d, keep, pcm, mime);
  } else {
    const type = d.recorder ? d.recorder.mimeType : (mime || 'audio/webm');
    const blob = new Blob(d.recordChunks, { type: type });
    d.recordChunks = [];
    d.recorder = null;
    if (blob.size) sendBufferedRecording(d, blob, keep, pcm);
    else {
      abandonPcm(pcm);
      if (keep) keep.end('stopped');
    }
  }
}

async function startRecording(d) {
  // Browsers hide the microphone from a page on plain HTTP, so say that
  // instead of blaming the browser.
  if (!window.isSecureContext) {
    console.info('[dictation] tap ignored: the page is not on HTTPS');
    toast('Recording needs HTTPS: Settings › Connections › Serve over', 'error');
    return;
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia ||
      !window.MediaRecorder) {
    console.info('[dictation] tap ignored: this browser cannot record');
    toast('Recording not supported on this browser', 'error');
    return;
  }
  if (_activeInstance && _activeInstance !== d.api) {
    console.info('[dictation] tap ignored: another dictation holds the mic');
    toast('Another dictation is already recording', 'error');
    return;
  }
  // Claim synchronously, before the first `await` — otherwise two taps
  // (e.g. dispatch-bar mic then a drawer reply-box mic) can both read
  // _activeInstance as falsy before either's getUserMedia() promise
  // settles, and both proceed. Released on every early-return
  // below; the 'stop' listener clears it on the normal path.
  _activeInstance = d.api;
  d.aborted = false;
  d.takeCtrl = new AbortController();
  d.timing = createTakeTiming();
  setArmingUI(d);
  d.onStart();
  // iOS starts an audio context only from the tap's own turn, so before any await.
  d.pcm.ctx = openPcmContext();
  // The permission prompt is the one wait between the tap and recording:
  // nothing after it awaits the network or the audio context.
  const stream = await acquireStream(d);
  if (!stream) { dropPcm(d); d.timing = null; return; }
  d.timing.mark('mic');
  const mime = pickAudioMime();
  if (!createRecorder(d, stream, mime)) { dropPcm(d); d.timing = null; return; }
  d.feed = createTakeFeed();
  d.recordChunks = [];
  d.chunkQueue = [];
  d.drain = null;
  d.chunksLost = 0;
  d.chunkSeq = 0;
  d.pcmPending = [];
  d.pcmPendingLen = 0;
  d.voiceSession = null;
  d.streaming = false;
  // Streaming sends the PCM capture, so a page with no audio context stays
  // single-shot without asking; so does a take started with Settings >
  // Performance > Live dictation streaming off. The switch is read once here,
  // so changing it mid-take applies from the next take.
  const streamable = streamingAllowed() && !!d.pcm.ctx;
  if (!streamingAllowed()) {
    console.info('[dictation] single-shot take: live dictation streaming is off in Settings');
  }

  // The recorder's own take is kept even when streaming: it is the upload of
  // last resort if the PCM capture fails.
  d.recorder.addEventListener('dataavailable', function (ev) {
    if (ev.data && ev.data.size) d.recordChunks.push(ev.data);
  });
  d.recorder.addEventListener('stop', function () { handleRecorderStop(d, stream, mime); });
  d.recorder.start();
  d.keep = keepTake(stream, d.recorder.mimeType || mime);
  // A streamable take's samples go to the feed, which holds them until its
  // session opens; the capture keeps them all for the single upload anyway.
  const timing = d.timing;
  const feed = d.feed;
  d.pcm.start = startPcmCapture(d.pcm.ctx, stream, streamable ? function (s) {
    timing.mark('first chunk');
    feed.push(s);
  } : null);
  d.pcm.ctx = null;
  // The capture keeps samples only once its context runs, so its lag behind
  // the recorder is audio the WAV lacks: logged, so it is measured.
  d.pcm.start.then(function (capture) { if (capture) timing.mark('pcm capture'); }, function () { /* logged by the capture */ });
  setRecordingUI(d, true);
  timing.mark('recording');
  watchTakePause(d, stream);
  watchTakeLevel(d, stream);
  if (streamable) connectTake(d);
}

function stopRecording(d) {
  if (d.recorder && d.recorder.state !== 'inactive') {
    try { d.recorder.stop(); } catch (_) { /* stop fires anyway */ }
  } else {
    setRecordingUI(d, false);
  }
}

// The finalizing phase: from stop until the transcript has settled. The
// button stays tappable — a tap now cancels — so it is aria-busy
// with a Cancel label, never `disabled`: iOS fires no tap on a disabled
// button, so a `disabled` button would strand a hung request for good
// with no way to cancel it.
function beginFinishing(d) {
  d.finishing = true;
  holdLabel(d, 'Cancel dictation');
  d.finishOp = { stopTimer: startWorkTimer(d.button, icon('mic')) };
  syncTrackId(d);
  return d.finishOp;
}

// Back to rest, once per phase. False when `op` was already ended (by a
// cancel or a dispose) — the caller's late settle then does nothing.
function endFinishing(d, op) {
  if (d.finishOp !== op) return false;
  d.finishOp = null;
  d.finishing = false;
  syncTrackId(d);
  op.stopTimer();
  releaseLabel(d);
  return true;
}

// Abandon a stopped take still finalizing: abort its requests, stop partials
// landing in the textarea and put the button at rest now, not whenever the
// aborted request comes back. Text already in the textarea stays. Returns
// whether a take was finalizing.
function dropFinishing(d) {
  const op = d.finishOp;
  if (!op) return false;
  if (d.takeCtrl) d.takeCtrl.abort();
  d.chunkQueue = [];
  d.pcmPending = [];
  d.pcmPendingLen = 0;
  d.drain = null;
  closeVoiceEvents(d);
  d.voiceSession = null;
  d.streaming = false;
  endFinishing(d, op);
  return true;
}

// Streamed stop: send the capture's last samples, ask the server for the
// whole take's transcript, settle the dictated span, tear down. A take that
// lost chunks, or whose finish failed, is sent whole to /api/transcribe
// instead, so the text the textarea keeps covers all of it. `keep`, the take's
// copy on disk, learns the outcome once the transcript landed.
async function finishStreaming(d, keep, pcm, mime) {
  const sid = d.voiceSession;
  const signal = d.takeCtrl.signal;
  const blob = new Blob(d.recordChunks, { type: (d.recorder && d.recorder.mimeType) || mime || 'audio/webm' });
  d.recordChunks = [];
  d.recorder = null;
  const op = beginFinishing(d);
  let outcome = 'stopped';
  let failure = '';
  // A dispose() or a cancel that lands mid-finalize: the
  // caller has moved on (a torn-down compose bar, a collapsed drawer, a
  // retry), so a late transcript must not be written into whatever textarea
  // getTextarea() now resolves to.
  const gone = function () { return d.aborted || d.finishOp !== op; };
  try {
    // Stopping the capture hands its tail to queuePcm before it resolves.
    let wav = null;
    try {
      const capture = await pcm;
      wav = capture ? await capture.stop() : null;
    } catch (exc) {
      console.info('[dictation] PCM capture did not finish', (exc && exc.message) || exc);
    }
    flushPcm(d);
    await drainChunks(d);
    if (gone()) return;
    let body = null;
    if (d.chunksLost) {
      console.info('[dictation] ' + d.chunksLost + ' chunk(s) never reached the server; sending the whole take instead');
    } else {
      try {
        body = await apiRawJson(
          '/api/transcribe/sessions/' + encodeURIComponent(sid) + '/finish',
          { method: 'POST', terminalToken: readTerminalToken(), signal: signal }
        );
      } catch (exc) {
        if (exc instanceof AuthRequiredError || gone()) throw exc;
        console.warn('[dictation] the streamed finish failed; sending the whole take instead', exc);
      }
    }
    if (gone()) return;
    if (body) {
      if (keep && wav) keep.wav(wav);
    } else {
      const upload = await uploadForm(blob, keep, Promise.resolve(wav ? { stop: function () { return wav; } } : null));
      if (gone()) return;
      body = await apiRawJson('/api/transcribe', {
        method: 'POST', terminalToken: readTerminalToken(), body: upload.fd, signal: signal,
      });
      if (gone()) return;
    }
    outcome = 'transcribed';
    if (body && body.silent) {
      // Nothing heard — drop the partial text and the span we anchored.
      renderDictation(d, '');
      toast('Nothing heard — silent recording', undefined, { icon: 'mic' });
    } else if (body && typeof body.transcript === 'string') {
      renderDictation(d, body.transcript);
      if (body.transcript) dictationLanded(d);
      toast('Transcribed — review, then tap Send.', 'good', { icon: 'mic' });
    }
    if (!gone()) d.getTextarea().focus();
  } catch (exc) {
    if (!gone()) {
      outcome = 'failed';
      failure = (exc && exc.message) || String(exc);
      apiFailToast('Transcription failed', exc);
    }
  } finally {
    // A cancelled phase was torn down by dropFinishing(); a new take may
    // own the session fields by now.
    if (d.finishOp === op) {
      closeVoiceEvents(d);
      d.voiceSession = null;
      d.streaming = false;
      endFinishing(d, op);
    }
    if (keep) keep.end(outcome, failure);
  }
}

// Single-shot: the whole take in one POST to /api/transcribe. `keep`, the
// take's copy on disk, learns the outcome only after the transcript landed.
async function sendBufferedRecording(d, blob, keep, pcm) {
  const signal = d.takeCtrl.signal;
  const op = beginFinishing(d);
  let outcome = 'stopped';
  let failure = '';
  let step = '';
  // A dispose() or a cancel that lands mid-request must not
  // write a late transcript into whatever textarea getTextarea() now
  // resolves to.
  const gone = function () { return d.aborted || d.finishOp !== op; };
  try {
    const upload = await uploadForm(blob, keep, pcm);
    step = upload.step;
    if (gone()) return;
    const body = await apiRawJson('/api/transcribe', {
      method: 'POST', terminalToken: readTerminalToken(), body: upload.fd, signal: signal,
    });
    if (gone()) return;
    outcome = 'transcribed';
    const text = body && body.transcript;
    if (body && body.silent) {
      toast('Nothing heard — silent recording', undefined, { icon: 'mic' });
      return;
    }
    if (!text) {
      toast('No transcript returned', undefined, { icon: 'mic' });
      return;
    }
    // Insert at the caret with a leading space when the textarea already
    // has trailing content, so dictation appends cleanly to typed text.
    const ta = d.getTextarea();
    const before = ta.value.slice(0, ta.selectionStart);
    const sep = (before && !/\s$/.test(before)) ? ' ' : '';
    ta.setRangeText(sep + text, ta.selectionStart, ta.selectionEnd, 'end');
    d.onRender();
    dictationLanded(d);
    ta.focus();
    toast('Transcribed — review, then tap Send.', 'good', { icon: 'mic' });
  } catch (exc) {
    if (!gone()) {
      outcome = 'failed';
      failure = (exc && exc.message) || String(exc);
      // The raw upload is the last resort, so a failure after it also names the
      // browser step that kept it from sending WAV.
      if (step && exc && exc.message) exc.message += ' (browser step that failed: ' + step + ')';
      apiFailToast('Transcription failed', exc);
    }
  } finally {
    endFinishing(d, op);
    if (keep) keep.end(outcome, failure);
  }
}

// Force-stop + release the mic and abandon this take, for a caller that
// is tearing the mount point down rather than just closing the bar
// — e.g. leaving the terminal, or a Board drawer collapsing
// out from under a per-render dictation instance. Unlike `stop`, which
// still runs finish/transcribe to settle the result into the textarea,
// `dispose` guarantees the mic and the app-wide `_activeInstance` mutex
// are released even mid-permission-prompt or mid-finalize, and drops the
// in-flight result instead of writing it into a textarea nobody owns
// anymore. Safe to call when idle (no-op beyond flipping `aborted`,
// which the next `startRecording()` clears) and safe to call more than
// once.
function disposeDictation(d) {
  d.aborted = true;
  // Abort the take's requests too: nothing will read their answers.
  if (d.takeCtrl) d.takeCtrl.abort();
  if (d.recorder && d.recorder.state !== 'inactive') {
    // The 'stop' handler releases the stream, clears _activeInstance and
    // (seeing aborted) skips finish/transcribe.
    try { d.recorder.stop(); } catch (_) { /* stop fires anyway */ }
    return;
  }
  // Not actively recording: release whatever was already claimed —
  // an in-flight getUserMedia() that resolved but never reached
  // .start() (the permission prompt re-checks aborted itself), or an
  // already-stopped take still awaiting its finalize network round trip
  // (recorder/stream are already null there; only the flag matters).
  if (d.stream) {
    d.stream.getTracks().forEach(function (tr) { tr.stop(); });
    d.stream = null;
  }
  if (_activeInstance === d.api) _activeInstance = null;
  dropFinishing(d);
  closeVoiceEvents(d);
  setRecordingUI(d, false);
}

function toggleDictation(d) {
  // one info line per tap saying what it did. A report of "the mic
  // needed two taps" then reads off the device console: no line means the
  // tap never reached us (touch/layout), "ignored"/"cancelled" means the
  // state swallowed it, "start" means we did begin.
  if (d.arming) {
    console.info('[dictation] tap ignored: the mic is still arming');
    return;
  }
  // A tap while the stopped take is still transcribing cancels it.
  if (dropFinishing(d)) {
    console.info('[dictation] tap cancelled the take that was still finalizing');
    toast('Dictation cancelled', undefined, { icon: 'mic' });
    return;
  }
  if (d.recorder && d.recorder.state === 'recording') {
    console.info('[dictation] tap: stop recording');
    stopRecording(d);
  } else {
    console.info('[dictation] tap: start recording');
    startRecording(d);
  }
}

/* One dictation mic bound to one button + one target textarea.
 *
 *   createDictation({
 *     button:      the 🎤 <button> (UI state is handled here),
 *     getTextarea: () => the target <textarea> (a getter, because drawer
 *                  reply boxes are built per render),
 *     onRender:    optional — called after each transcript render (the
 *                  compose bar re-grows its textarea),
 *     onStart:     optional — called when recording starts (the compose
 *                  bar silences an in-flight read-aloud),
 *     onTranscript: optional — called when a take put text in the textarea,
 *     noticeEl:    optional — element that shows the input name and the
 *                  no-sound banner while recording,
 *   }) → { toggle, stop, dispose, isRecording, isBusy }
 */
export function createDictation(opts) {
  const d = newDictationState(opts);
  syncTrackId(d);
  if (d.button) watchWithheldClick(d);
  d.api = {
    toggle: function () { toggleDictation(d); },
    stop: function () { stopRecording(d); },
    dispose: function () { disposeDictation(d); },
    isRecording: function () {
      return !!(d.recorder && d.recorder.state === 'recording');
    },
    // True while actively recording OR while a stopped take is still
    // finalizing — the window a caller like Send must not race.
    isBusy: function () {
      return !!(d.recorder && d.recorder.state === 'recording') || d.finishing;
    },
  };
  return d.api;
}
