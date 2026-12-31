/* The processes behind a CPU percentage (a session row's, or the session
 * view header's): the sheet a tap on it opens (GET .../load), read while it is open. Loaded on that first tap.
 */

import { els, state } from '../state.js';
import { jsonApi, sessionRoute } from '../api.js';
import { setAsyncState } from '../widgets/async-state.js';
import { actionRow } from '../widgets/action-rows.js';
import { startPoll } from '../_vendored/data/poll/poll.js';
import { loadText, memoryText } from './lane-load.js';

const SHEET_POLL_MS = 5000;

let view = null;   // { session, open, poll } while the sheet is open
let wired = false;

function share(percent) {
  if (typeof percent !== 'number') return 'CPU unknown';
  return 'CPU ' + (percent > 0 && percent < 1 ? '<1' : Math.round(percent)) + '%';
}

function processRow(p) {
  return actionRow({
    className: 'lane-process',
    title: p.entry ? p.name + ' · ' + p.entry : p.name,
    meta: share(p.cpu_percent) + ' · ' + memoryText(p.memory_mb) + ' · pid ' + p.pid,
    inert: true,
  }).li;
}

function render(data) {
  els.laneSummary.textContent = loadText(data.load);
  if (data.state !== 'ok') {
    els.laneRows.replaceChildren();
    els.laneMore.hidden = true;
    setAsyncState(els.laneState, 'error', { message: 'The processes can’t be read right now.' });
    return;
  }
  const rows = data.processes.map(processRow);
  els.laneRows.replaceChildren.apply(els.laneRows, rows);
  const hidden = data.total - rows.length;
  els.laneMore.hidden = hidden <= 0;
  els.laneMore.textContent = hidden > 0 ? 'And ' + hidden + ' quieter processes' : '';
  if (rows.length) setAsyncState(els.laneState, 'ready');
  else setAsyncState(els.laneState, 'empty', { message: 'No processes in this lane', glyph: 'gauge' });
}

async function read(target) {
  let data = null;
  try {
    data = await jsonApi(sessionRoute(target.session.session_id, '/load'));
  } catch (_) {
    data = null;
  }
  if (view !== target) return;
  render(data || { state: 'unknown', load: null });
}

// Whether the session view is already showing this session.
function onScreen(session) {
  return !!state.sessionView && state.sessionView.session.session_id === session.session_id;
}

function wire() {
  wired = true;
  els.laneClose.addEventListener('click', function () { els.laneSheet.close(); });
  els.laneOpen.addEventListener('click', function () {
    const target = view;
    els.laneSheet.close();
    if (target && !onScreen(target.session)) target.open(target.session);
  });
  els.laneSheet.addEventListener('close', function () {
    if (view && view.poll) view.poll.stop();
    view = null;
  });
}

// `open` and `title` come from sessions.js, which this module must not import.
export function openLaneProcesses(s, open, title) {
  if (!els.laneSheet || els.laneSheet.open) return;
  if (!wired) wire();
  const target = view = { session: s, open: open, poll: null };
  els.laneName.textContent = title;
  els.laneOpen.textContent = onScreen(s) ? 'Done' : 'Open session';
  els.laneSummary.textContent = loadText(s.load);
  els.laneRows.replaceChildren();
  els.laneMore.hidden = true;
  setAsyncState(els.laneState, 'loading', { message: 'Reading processes…', glyph: 'hourglass' });
  els.laneSheet.showModal();
  target.poll = startPoll(function () { return read(target); }, SHEET_POLL_MS);
  target.poll.kick();
}
