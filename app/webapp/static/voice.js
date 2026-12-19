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
 * starts as soon as the mic is granted (the vendored recorder,
 * _vendored/recorder): the session opens behind it, gets the audio held
 * meanwhile first, and a take stopped before it opens goes up as the one upload. The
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
import { watchMicLongPress } from './shared/voice-mic-picker.js';
import { attachMicNotice } from './_vendored/mic-notice/mic-notice.js';
import { REMOTE_MIC_HINT, inRemoteDesktopSession } from './voice-remote.js';
import { watchForPause } from './voice-autostop.js';
import { keepTake } from './shared/voice-keep.js';
import { abandonPcm, closeQuietly, openPcmContext, startPcmCapture } from './shared/voice-pcm.js';
import {
  closeVoiceEvents, drainChunks, flushPcm, newStreamState, openStreamSession,
  queuePcm, renderDictation, startStreamedSpan,
} from './shared/voice-stream.js';
import { createRecorder, createTakeFeed } from './_vendored/recorder/recorder.js';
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
// both. webm stays as the fallback for a browser with no mp4 recorder. The
// recorder takes this as its `mime`, in place of its own webm-first default.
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
    // The vendored recorder (its state is idle, arming, recording or stopping),
    // set by createDictation once this state exists for its callbacks to close over.
    recorder: null,
    // The take's own recording as the recorder delivers it, and its MIME type:
    // the whole-take upload of last resort when a streamed take loses chunks.
    recordChunks: [],
    takeMime: '',
    // The take's PCM capture: the audio context opened in the tap, then its capture promise.
    pcm: { ctx: null, start: null },
    // The take's copy on disk (voice-keep.js), from start until its stop.
    keep: null,
    // The take's PCM samples, held until its session opens; whether the take
    // may open one at all (streaming on and an audio context to capture with).
    feed: null,
    streamable: false,
    // True from the stop tap until the recorder's end handler runs: a tap in
    // that gap would start a second take, which the recorder refuses.
    stopping: false,
    // Set by dispose(): the background session open checks this after resuming
    // and bails out; the take's end handler checks it to skip finish/transcribe
    // for a caller that no longer wants this take. Reset at the top of every
    // startRecording(), so a disposed-while-idle instance can record again normally.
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
    // The picked input `{ id, label }`, or null for the default; set at every start.
    pick: null,
    // A hold opened the picker: the tap fallback must not run that touch.
    micHeld: false,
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
  if (d.recorder.state === 'recording') return 'stop';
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
    if (ev.pointerType !== 'touch' || button.disabled || d.micHeld) return;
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
    if (d.recorder.state !== 'recording') return;
    console.info('[dictation] auto-stop: ' + pauseMs / 1000 + ' s of quiet after speech');
    usage.track('mic.auto-stop');
    try { if (navigator.vibrate) navigator.vibrate(60); } catch (_) { /* no haptic */ }
    stopRecording(d);
  });
  if (!d.pauseWatch) console.info('[dictation] auto-stop off for this take: the input level cannot be measured');
}

// Releases the take's audio context when no capture will use it.
function dropPcm(d) { closeQuietly(d.pcm.ctx); d.pcm.ctx = null; }

// The recorder's transport hook: opens the take's streamed session while it
// already records, never on the tap's path. Once open, the PCM samples the feed
// held since the take began go up first, in order, then each new run. A stop,
// cancel or dispose before then aborts `signal` and the take goes up as one
// upload; so does a take whose PCM capture never started. The endpoint has no
// abort route, so a session that opened too late is left for the server to drop
// once it has been idle. Resolves the recorder's chunk sink, or null for the
// single upload.
async function openTakeSession(d, signal) {
  if (!d.streamable) return null;
  const sid = await openStreamSession(signal);
  const capture = sid && d.pcm.start ? await d.pcm.start.catch(function () { return null; }) : null;
  // Nothing awaits between this check and the return, so the recorder cannot
  // drop the answer after the fields below are set.
  if (signal.aborted || d.aborted) return null;
  if (!capture) {
    d.feed.take();
    if (sid) console.info('[dictation] PCM capture did not start; this take goes single-shot');
    return null;
  }
  d.voiceSession = sid;
  d.streaming = true;
  console.info('[dictation] streaming this take');
  startStreamedSpan(d);
  d.feed.connect(function (samples) { queuePcm(d, samples); });
  // The PCM capture feeds the session; the recorder's own chunks are kept
  // whole for the upload of last resort.
  return function (blob) { d.recordChunks.push(blob); };
}

// The recorder started: the mic is granted and the take records. Everything
// here reads the stream the recorder holds, so none of it delays the capture.
function takeRecording(d, rec) {
  const stream = rec.stream;
  d.takeMime = rec.mime;
  d.keep = keepTake(stream, rec.mime);
  // A streamable take's samples go to the feed, which holds them until its
  // session opens; the capture keeps them all for the single upload anyway.
  const timing = d.recorder.timing;
  const feed = createTakeFeed();
  d.feed = feed;
  d.pcm.start = startPcmCapture(d.pcm.ctx, stream, d.streamable ? function (samples) {
    timing.mark('first chunk');
    feed.push(samples);
  } : null);
  d.pcm.ctx = null;
  setRecordingUI(d, true);
  logTakeSource(d, stream);
  watchTakePause(d, stream);
  watchTakeLevel(d, stream);
}

// One line per take naming the input it records from, so a wrong-mic report
// can be read off the console.
function logTakeSource(d, stream) {
  const track = stream.getAudioTracks ? stream.getAudioTracks()[0] : null;
  const name = (track && track.label) || (d.pick && d.pick.label) || 'unnamed input';
  console.info('[dictation] source: ' + name + (d.pick ? ' (picked)' : ' (default)'));
}

// A picked microphone that is no longer there (a headset unplugged between the
// pick and the grant) is refused with one of these.
function pickedMicGone(d, exc) {
  return !!d.pick && !!exc && (exc.name === 'OverconstrainedError' || exc.name === 'NotFoundError');
}

// The mic or the recorder could not start; the recorder is ready for the next tap.
async function takeFailed(d, exc, stage) {
  if (_activeInstance === d.api) _activeInstance = null;
  dropPcm(d);
  setRecordingUI(d, false);
  if (stage === 'mic' && pickedMicGone(d, exc)) {
    console.info('[dictation] the picked microphone is gone (' + exc.name + '): recording from the default');
    toast('That microphone is gone: recording from the default one', undefined, { icon: 'mic' });
    startRecording(d);
    return;
  }
  if (stage === 'recorder') {
    apiFailToast('Recorder failed', exc);
    return;
  }
  // No device at all is what a Remote Desktop session without a redirected
  // mic reports; any other refusal (permission, in use) keeps its own text.
  if (exc && exc.name === 'NotFoundError' && (await inRemoteDesktopSession())) {
    toast(REMOTE_MIC_HINT, 'error', { ms: 9000 });
  } else {
    apiFailToast('Microphone unavailable', exc);
  }
}

// The take is over and the mic already released: finish the streamed session,
// upload the buffered take, or drop it (a cancel, or a dispose).
function takeEnded(d, end) {
  d.stopping = false;
  const keep = d.keep;
  d.keep = null;
  const pcm = d.pcm.start;
  d.pcm.start = null;
  if (d.feed) d.feed.take();
  if (keep) keep.stop();
  dropPcm(d);
  clearInputNotice(d);
  setRecordingUI(d, false);
  if (_activeInstance === d.api) _activeInstance = null;
  if (end.reason === 'cancel' || d.aborted) {
    // dispose() ended the take: it is abandoned, not just paused.
    d.recordChunks = [];
    closeVoiceEvents(d);
    d.voiceSession = null;
    d.streaming = false;
    abandonPcm(pcm);
    if (keep) keep.end('stopped');
    return;
  }
  if (end.streamed) {
    finishStreaming(d, keep, pcm);
  } else if (end.blob) {
    sendBufferedRecording(d, end.blob, keep, pcm);
  } else {
    abandonPcm(pcm);
    if (keep) keep.end('stopped');
  }
}

// One recorder per mic: the vendored core owns the mic grant, the slicing, the
// held chunks and the release; this file owns the transport and the UI.
function makeRecorder(d) {
  return createRecorder({
    mime: pickAudioMime(),
    // Read when the take asks for the mic, so a picked input applies to that take only.
    get constraints() {
      return d.pick ? { audio: { deviceId: { exact: d.pick.id } } } : null;
    },
    openSession: function (signal) { return openTakeSession(d, signal); },
    onRecording: function (rec) { takeRecording(d, rec); },
    onEnd: function (end) { takeEnded(d, end); },
    onError: function (exc, stage) { takeFailed(d, exc, stage); },
  });
}

function startRecording(d, pick) {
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
  // Claim synchronously, before the recorder's first `await` — otherwise two
  // taps (e.g. dispatch-bar mic then a drawer reply-box mic) can both read
  // _activeInstance as falsy before either's getUserMedia() promise
  // settles, and both proceed. Released when the take ends or fails.
  _activeInstance = d.api;
  d.aborted = false;
  d.pick = pick || null;
  d.takeCtrl = new AbortController();
  d.recordChunks = [];
  d.chunkQueue = [];
  d.drain = null;
  d.chunksLost = 0;
  d.chunkSeq = 0;
  d.pcmPending = [];
  d.pcmPendingLen = 0;
  d.voiceSession = null;
  d.streaming = false;
  setArmingUI(d);
  d.onStart();
  // iOS starts an audio context only from the tap's own turn, so before any await.
  d.pcm.ctx = openPcmContext();
  // Streaming sends the PCM capture, so a page with no audio context stays
  // single-shot without asking; so does a take started with Settings >
  // Performance > Live dictation streaming off. The switch is read once here,
  // so changing it mid-take applies from the next take.
  d.streamable = streamingAllowed() && !!d.pcm.ctx;
  if (!streamingAllowed()) {
    console.info('[dictation] single-shot take: live dictation streaming is off in Settings');
  }
  // The permission prompt is the one wait between the tap and recording:
  // nothing after it awaits the network or the audio context.
  d.recorder.start();
}

function stopRecording(d) {
  // Set first: a recorder may end the take from inside stop(), which clears it.
  const wasStopping = d.stopping;
  d.stopping = true;
  if (d.recorder.stop()) return;
  d.stopping = wasStopping;
  // Nothing recording: put the button at rest, unless the mic is still arming.
  if (!d.arming) setRecordingUI(d, false);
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
async function finishStreaming(d, keep, pcm) {
  const sid = d.voiceSession;
  const signal = d.takeCtrl.signal;
  const blob = new Blob(d.recordChunks, { type: d.takeMime || 'audio/webm' });
  d.recordChunks = [];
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
  const recording = d.recorder.state === 'recording';
  // The recorder's end handler releases the mic and, seeing aborted, skips
  // finish/transcribe. A cancel during the permission prompt hands the late
  // grant straight back, so the button is put at rest below without waiting.
  d.recorder.cancel();
  if (recording) return;
  // Not actively recording: release what was already claimed — the mutex, and
  // an already-stopped take still awaiting its finalize network round trip.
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
  if (d.recorder.state === 'recording') {
    console.info('[dictation] tap: stop recording');
    stopRecording(d);
  } else if (d.stopping) {
    console.info('[dictation] tap ignored: the take is still stopping');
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
  d.recorder = makeRecorder(d);
  syncTrackId(d);
  if (d.button) {
    watchWithheldClick(d);
    watchMicLongPress(d.button, {
      canPick: function () {
        return !d.arming && !d.stopping && !d.finishing && !d.api.isRecording();
      },
      start: function (pick) {
        console.info('[dictation] hold: start recording');
        startRecording(d, pick);
      },
      held: function (on) { d.micHeld = on; },
    });
  }
  d.api = {
    toggle: function () { toggleDictation(d); },
    stop: function () { stopRecording(d); },
    dispose: function () { disposeDictation(d); },
    isRecording: function () { return d.recorder.state === 'recording'; },
    // True while actively recording OR while a stopped take is still
    // finalizing — the window a caller like Send must not race.
    isBusy: function () {
      return d.recorder.state === 'recording' || d.finishing;
    },
  };
  return d.api;
}
