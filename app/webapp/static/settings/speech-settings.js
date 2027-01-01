/* Settings › Speech to text: the switch, the endpoint fields and the
 * connection test behind every record button.
 *
 * Config rides the same round trip as every Settings field (`patchConfig`
 * POSTs, then re-reads GET /api/config). The API key is write-only: the
 * server reports only whether one is set, so its field is always blank and a
 * change replaces the key, while "Remove key" clears it.
 *
 * Recent recordings lists the dictation takes kept on this PC
 * (src/recordings.py), newest first, each with Play and Transcribe (the take is
 * converted to WAV in the browser first, so no ffmpeg is needed); a
 * transcript shows under its take with Copy. The list loads when the sheet
 * opens and on Refresh. Its routes sit behind the same passkey gate as a
 * dictation upload.
 */

import { els } from '../state.js';
import { apiFailToast, apiRaw, apiRawJson, jsonApi, toast, writeClipboard } from '../api.js';
import { runBusy } from '../_vendored/controls/button/busy.js';
import { ensureTerminalToken, terminalJsonApi } from '../shell/webauthn.js';
import { patchConfig, wireConfigSwitch } from './claude-options.js';
import { setSwitch } from '../_vendored/controls/switch/switch.js';
import { showNumberRow } from '../_vendored/controls/row-control/number-row.js';
import { HUB_SOURCES } from './hub-settings.js';

// The connection test's verdicts, strongest first: only `transcribes` proves a
// recording would come back as text.
const _STATE_WORD = {
  transcribes: 'Transcribes',
  refuses_audio: 'Refuses audio',
  reachable: 'Reachable',
  refused: 'Refused',
  unknown: 'Unknown',
};

// Saves still in flight, so the connection test never probes with a
// half-saved endpoint: a field's `change` fires on blur, just before the tap.
let pending = Promise.resolve();

function save(patch, message) {
  pending = pending.then(async function () {
    if (await patchConfig(patch) && message) toast(message, 'good');
  });
  return pending;
}

function setValue(el, value) {
  if (el && el !== document.activeElement) el.value = value;
}

// With the base URL blank the local hub stands in: say which one, or why none.
function renderEndpoint(s) {
  const line = document.getElementById('speechEndpoint');
  if (!line) return;
  const to = s.endpoint;
  line.hidden = !!s.base_url || !to;
  if (line.hidden) return;
  if (!to.url) line.textContent = 'Not confirmed: ' + to.reason + '.';
  else if (to.source === 'saved') line.textContent = 'Audio goes to ' + to.url + ' (from the saved hub address).';
  else line.textContent = 'Audio goes to ' + to.url + ' (' + HUB_SOURCES[to.source] + ', not saved).';
}

export function renderSpeech(cfg) {
  const s = (cfg && cfg.speech) || {};
  if (els.speechEnabledToggle) setSwitch(els.speechEnabledToggle, s.enabled === true);
  setValue(els.speechBaseUrl, s.base_url || '');
  renderEndpoint(s);
  setValue(els.speechModel, s.model || '');
  if (els.speechApiKeyState) {
    els.speechApiKeyState.textContent = s.api_key_set ? 'A key is set.' : 'No key set.';
  }
  if (els.speechApiKeyClear) els.speechApiKeyClear.hidden = !s.api_key_set;
  if (els.speechKeepHours) {
    if (s.keep_recordings_hours_max != null) els.speechKeepHours.dataset.max = s.keep_recordings_hours_max;
    if (els.speechKeepHours !== document.activeElement) {
      showNumberRow(els.speechKeepHours, s.keep_recordings_hours != null ? s.keep_recordings_hours : '');
    }
  }
}

// What the Settings row shows: the state of dictation at a glance.
export function speechValue(s, pending) {
  if (!s || !s.enabled) return 'Off';
  if (s.endpoint && s.endpoint.url) return 'On';
  return pending ? 'Looking…' : 'No URL';
}

function showResult(state, detail) {
  const out = els.speechTestResult;
  out.textContent = _STATE_WORD[state] + ': ' + detail;
  out.dataset.state = state;
  out.hidden = false;
}

async function testConnection() {
  const out = await runBusy(els.speechTest, async function () {
    els.speechTestResult.hidden = true;
    await pending;
    const body = await jsonApi('/api/speech/test', { method: 'POST' });
    const state = _STATE_WORD[body.state] ? body.state : 'unknown';
    showResult(state, body.detail || '');
    return state;
  }, {
    done: function (state) { return 'Speech test: ' + _STATE_WORD[state]; },
    // A refusal to even run the probe (no base URL) is the server's own text.
    fail: 'Test failed',
  });
  if (!out.ok && !out.ignored) {
    showResult('unknown', (out.error && out.error.message) || 'The test could not run.');
  }
}

// ------------------------------------------------------ recent recordings
const _RECORDINGS = '/api/transcribe/recordings';
const _STATUS_WORD = {
  recording: 'Recording',
  transcribed: 'Transcribed',
  failed: 'Failed',
  stopped: 'Not transcribed',
  incomplete: 'Incomplete',
};
// Object URLs of takes played since the list was last drawn, freed on redraw.
let playUrls = [];

function lengthText(ms) {
  const total = Math.round((ms || 0) / 1000);
  return Math.floor(total / 60) + ':' + String(total % 60).padStart(2, '0');
}

function whenText(created) {
  return new Date(created * 1000).toLocaleString([], {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

function setStatus(row, status, error, note) {
  const word = row.querySelector('.speech-recording-status');
  word.dataset.status = status;
  word.textContent = _STATUS_WORD[status] || status;
  const err = row.querySelector('.speech-recording-error');
  // The server keeps an error only on a failed take (src/recordings.py), so the
  // note, why the browser could not convert it, shows beside that error only.
  const why = error ? [error, note && 'Browser conversion: ' + note + '.'] : [];
  err.textContent = why.filter(Boolean).join(' ');
  err.hidden = !err.textContent;
}

async function play(take, row, btn) {
  btn.disabled = true;
  try {
    const res = await apiRaw(_RECORDINGS + '/' + take.id + '/audio', {
      terminalToken: await ensureTerminalToken(),
    });
    if (!res.ok) throw Object.assign(new Error('HTTP ' + res.status), { status: res.status });
    const url = URL.createObjectURL(await res.blob());
    playUrls.push(url);
    let audio = row.querySelector('audio');
    if (!audio) {
      audio = el('audio');
      audio.controls = true;
      row.querySelector('.speech-recording-actions').after(audio);
    }
    audio.src = url;
    audio.play().catch(function () { /* the controls stay for a manual play */ });
  } catch (exc) {
    apiFailToast('Could not play the recording', exc);
  } finally {
    btn.disabled = false;
  }
}

function showTranscript(row, text) {
  let box = row.querySelector('.speech-recording-result');
  if (!box) {
    box = el('div', 'speech-recording-result');
    const p = el('p', 'speech-recording-text');
    const copy = el('button', 'button-surface', 'Copy');
    copy.type = 'button';
    copy.dataset.track = 'speech.recording-copy';
    // The row is the clipboard host, so the plain-http fallback sits inside the
    // open sheet: the page behind a modal is inert and takes no selection. The
    // sheet has no toast of its own, so the result goes to the page's.
    copy.addEventListener('click', function () {
      writeClipboard(p.textContent, { host: row }).then(
        function () { toast('Transcript copied', 'good'); },
        function (exc) { apiFailToast('Could not copy the transcript', exc); }
      );
    });
    const actions = el('div', 'speech-recording-actions');
    actions.append(copy);
    box.append(p, actions);
    row.append(box);
  }
  box.querySelector('.speech-recording-text').textContent = text || '(nothing heard)';
}

// The kept take as the 16 kHz mono WAV, converted here with Web Audio (the
// path live dictation takes), so no ffmpeg is needed on the PC. Null when the
// audio cannot be fetched or this browser cannot decode it: the server then
// gets the stored recording and converts it if it can. `why.note` carries the
// browser's own reason when it could not, for the row to show beside the error.
async function takeAsWav(take, why) {
  try {
    const res = await apiRaw(_RECORDINGS + '/' + take.id + '/audio', {
      terminalToken: await ensureTerminalToken(),
    });
    if (!res.ok) throw new Error('the recording could not be fetched (HTTP ' + res.status + ')');
    const { takeToWav } = await import('../shared/voice-wav.js');
    return await takeToWav(await res.blob(), function (reason) { why.note = reason; });
  } catch (exc) {
    why.note = (exc && exc.message) || String(exc);
    console.info('[dictation] kept take not converted in the browser: ' + why.note);
    return null;
  }
}

async function transcribe(take, row, btn) {
  const why = { note: '' };
  const out = await runBusy(btn, async function () {
    const wav = await takeAsWav(take, why);
    const url = _RECORDINGS + '/' + take.id + '/transcribe';
    let body;
    if (wav) {
      const fd = new FormData();
      fd.append('file', wav, 'recording.wav');
      body = await apiRawJson(url, { method: 'POST', terminalToken: await ensureTerminalToken(), body: fd });
    } else {
      body = await terminalJsonApi(url, { method: 'POST' });
    }
    setStatus(row, 'transcribed', '');
    showTranscript(row, (body && body.transcript) || '');
  }, { start: 'Transcribing…', done: 'Transcribed', fail: 'Transcription failed' });
  if (!out.ok && !out.ignored) {
    setStatus(row, 'failed', (out.error && out.error.message) || '', why.note);
  }
}

function rowFor(take) {
  const row = el('li', 'speech-recording');
  row.dataset.recordingId = take.id;
  const head = el('div', 'speech-recording-head');
  head.append(
    el('span', 'speech-recording-when', whenText(take.created)),
    el('span', 'speech-recording-meta', lengthText(take.ms)),
    el('span', 'speech-recording-status'),
  );
  const error = el('p', 'field-help speech-recording-error');
  const actions = el('div', 'speech-recording-actions');
  const playBtn = el('button', 'button-surface', 'Play');
  playBtn.type = 'button';
  playBtn.dataset.track = 'speech.recording-play';
  playBtn.addEventListener('click', function () { play(take, row, playBtn); });
  const txBtn = el('button', 'button-tint', 'Transcribe');
  txBtn.type = 'button';
  txBtn.dataset.track = 'speech.recording-transcribe';
  txBtn.addEventListener('click', function () { transcribe(take, row, txBtn); });
  // A take whose first chunk never landed has no audio to play or send.
  playBtn.disabled = txBtn.disabled = !take.bytes;
  actions.append(playBtn, txBtn);
  row.append(head, error, actions);
  setStatus(row, take.status, take.error, take.note);
  return row;
}

async function loadRecordings() {
  const list = els.speechRecordings;
  const note = els.speechRecordingsState;
  if (!list || !note) return;
  try {
    const body = await terminalJsonApi(_RECORDINGS);
    const takes = (body && body.recordings) || [];
    playUrls.forEach(function (u) { URL.revokeObjectURL(u); });
    playUrls = [];
    list.replaceChildren(...takes.map(rowFor));
    note.textContent = 'No recordings kept.';
    note.hidden = takes.length > 0;
  } catch (exc) {
    note.textContent = 'Could not read the recordings.';
    note.hidden = false;
    apiFailToast('Recordings', exc);
  }
}

export function wireSpeech() {
  wireConfigSwitch(els.speechEnabledToggle, 'speech_enabled', { label: 'Dictation' });
  [
    [els.speechBaseUrl, 'speech_base_url', 'Speech base URL saved.'],
    [els.speechModel, 'speech_model', 'Speech model saved.'],
  ].forEach(function (f) {
    if (!f[0]) return;
    f[0].addEventListener('change', function () {
      save({ [f[1]]: f[0].value.trim() }, f[2]);
    });
  });
  if (els.speechApiKey) {
    els.speechApiKey.addEventListener('change', function () {
      const key = els.speechApiKey.value.trim();
      if (!key) return;
      els.speechApiKey.value = '';
      save({ speech_api_key: key }, 'Speech API key saved.');
    });
  }
  if (els.speechApiKeyClear) {
    els.speechApiKeyClear.addEventListener('click', function () {
      save({ speech_api_key: '' }, 'Speech API key removed.');
    });
  }
  if (els.speechTest) els.speechTest.addEventListener('click', testConnection);
  if (els.speechRecordingsRefresh) els.speechRecordingsRefresh.addEventListener('click', loadRecordings);
  // The list is read each time the sheet opens, however it was opened.
  const sheet = document.getElementById('speechSheet');
  if (sheet) {
    new MutationObserver(function () {
      if (sheet.open) loadRecordings();
    }).observe(sheet, { attributes: true, attributeFilter: ['open'] });
  }
}
