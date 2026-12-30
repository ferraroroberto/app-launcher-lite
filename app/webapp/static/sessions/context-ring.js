/* Context ring in the session overlay's bar.
 *
 * How full the open session's context window is, as a ring whose border
 * fills with the percentage and a label beside it, just before the
 * Terminal ⇄ Chat toggle. A tap opens the context sheet. A Copilot session
 * whose footer shows the AI credits it has spent gets them in the same label
 * ("9% · 5.6 AIC") and as a second line on the sheet; without the figure,
 * nothing is drawn for it, never a zero. The value is Copilot's own: the
 * server reads it off the footer on the session's terminal screen
 * (GET /api/claude-code/sessions/{sid}/context). Where a narrow terminal cuts
 * the footer's percent off, the server estimates it from the session's event
 * log (percent_estimated), and the sheet says so.
 *
 * The ring is never hidden: the chat sits beside it, and a missing ring says
 * nothing. An unknown value is an empty muted ring labelled "–", and its
 * title says why; a value the screen no longer shows is drawn faded
 * (data-state: ready | stale | empty, the design system's words). A detached session has no screen to
 * read and is never asked.
 *
 * The same read carries the session's CPU and memory (`load`): the sheet
 * lists them after the context figure, the ring's tooltip says them, and a
 * grey CPU ring follows this one (lane-load.js).
 *
 * Polled on its own route, never the transcript, so a window sitting on
 * Terminal still fetches no chat: once on open and on every mode
 * switch (session-overlay.js calls syncContextRing), then every
 * CONTEXT_POLL_MS while the overlay is open and the page is visible.
 */

import { els, state } from '../state.js';
import { jsonApi, sessionRoute } from '../api.js';
import { contextTier, fmtCredits } from '../shared/format.js';
import { cpuText, loadToastText, memoryText, renderHeaderRing } from './lane-load.js';
import { bindLongPressHint } from '../widgets/long-press-hint.js';
import { startPoll } from '../_vendored/data/poll/poll.js';

const CONTEXT_POLL_MS = 10000;
// Matches the <circle r="9"> in index.html. The dash length is computed
// rather than set through pathLength, which older iOS WebKit ignores for
// stroke-dasharray.
const RING_RADIUS = 9;
const RING_LENGTH = 2 * Math.PI * RING_RADIUS;
// Why there is no figure, by the route's `reason`; any other is NOT_REPORTED.
const NOT_REPORTED = 'not reported yet';
const UNREADABLE = 'the terminal can’t be read';
const UNKNOWN_WHY = {
  compacted: 'not reported since the last compaction',
  detached: 'a detached session has no terminal to read',
  session_not_found: 'the session has ended',
  session_host_unreachable: UNREADABLE,
  no_screen: UNREADABLE,
};

// The viewed session's poll, and the session it reads. The id also keeps a
// number read for one session from showing over another.
let poll = null;
let pollSid = null;
// What the ring last drew: {percent, credits, stale, estimated, why}.
let drawn = {};

// The open session as the list knows it (kind / agent), falling back to the
// object the overlay was opened with — the same resolution as the ⋮ menu.
function viewSession() {
  const v = state.sessionView;
  if (!v) return null;
  const sid = v.session.session_id;
  return (state.sessions || []).find(function (x) { return x.session_id === sid; }) || v.session;
}

// Only a full-control session has a terminal screen the server can read.
function ringAllowed(s) {
  return !!s && s.kind !== 'remote';
}

// The session the ring should be asking about right now, or null.
function ringTarget() {
  const s = viewSession();
  return ringAllowed(s) ? s.session_id : null;
}

function num(value) {
  return typeof value === 'number' && isFinite(value) ? value : null;
}

// Fill `ring`'s arc to `percent` and give it the context colour tier. An open
// sub-agent's ring (subagent-view.js) shares it.
export function drawArc(ring, percent) {
  const filled = percent == null ? 0 : Math.max(0, Math.min(100, percent));
  const dash = (RING_LENGTH * filled / 100).toFixed(2);
  ring.querySelector('.context-ring-fill')
    .setAttribute('stroke-dasharray', dash + ' ' + RING_LENGTH.toFixed(2));
  const tier = percent == null ? '' : contextTier(percent);
  ring.dataset.tier = tier === 'warn' || tier === 'danger' ? tier : 'normal';
}

function render(reading) {
  const btn = els.contextRing;
  if (!btn) return;
  drawn = reading;
  const percent = num(reading.percent);
  const credits = num(reading.credits);
  const known = percent != null;
  drawArc(btn, percent);
  btn.dataset.state = !known ? 'empty' : reading.stale ? 'stale' : 'ready';
  let label = known ? 'Context window ' + percent + '% used'
    : 'Context use unknown: ' + (reading.why || NOT_REPORTED);
  if (known && reading.estimated) label += ', estimated';
  if (known && reading.stale) label += ', last seen';
  if (credits != null) label += ', ' + fmtCredits(credits, 2) + ' AI credits used';
  if (els.contextRingLabel) {
    const shown = known ? percent + '%' : '–';
    els.contextRingLabel.replaceChildren();
    if (credits == null) {
      els.contextRingLabel.append(shown);
    } else {
      // The unit drops on the narrowest phones (CSS), so the percent and the
      // credits both still fit; the sheet names the unit.
      const unit = document.createElement('span');
      unit.className = 'context-ring-unit';
      unit.textContent = ' AIC';
      els.contextRingLabel.append(shown + ' · ' + fmtCredits(credits), unit);
    }
  }
  const load = reading.load || null;
  if (load) label += ', ' + loadToastText(load);
  btn.title = label;
  btn.setAttribute('aria-label', label);
  renderHeaderRing(els.laneHeaderRing, load);
}

function dropPoll() {
  if (poll) poll.stop();
  poll = null;
  pollSid = null;
}

async function readContext(sid) {
  let body = null;
  try {
    body = await jsonApi(sessionRoute(sid, '/context'));
  } catch (_) {
    body = null;
  }
  if (sid !== pollSid || sid !== ringTarget()) return;   // the overlay moved on meanwhile
  if (!body) {
    // A failed request says nothing new: what was read stays, as last seen.
    render(num(drawn.percent) == null ? { why: UNREADABLE } : Object.assign({}, drawn, { stale: true }));
    return;
  }
  render({
    percent: body.percent,
    credits: body.ai_credits,
    stale: body.percent_stale || body.stale || !body.available,
    estimated: !!body.percent_estimated,
    why: UNKNOWN_WHY[body.reason],
    load: body.load,
  });
  // A session that is gone won't come back: stop asking until it is reopened.
  if (body.reason === 'session_not_found') dropPoll();
}

// Called whenever the answer to "should the ring be polling, and for which
// session?" may have changed: open, mode switch, close.
export function syncContextRing() {
  const sid = ringTarget();
  if (sid !== pollSid) {
    dropPoll();
    render({});
    if (sid) {
      pollSid = sid;
      // A session that stops having a screen to read while it is open (it
      // turned into a detached one) is asked nothing more.
      poll = startPoll(function () { return readContext(sid); }, CONTEXT_POLL_MS, {
        activeWhile: function () { return ringTarget() === sid; },
      });
    }
  }
  const s = viewSession();
  if (s && !ringAllowed(s)) render({ why: UNKNOWN_WHY.detached });
  if (poll) poll.kick();
}

// The sheet reads what the ring last drew, so the two never disagree.
function openContextSheet() {
  const sheet = document.getElementById('contextSheet');
  if (!sheet) return;
  const percent = num(drawn.percent);
  const credits = num(drawn.credits);
  sheet.querySelector('#contextSheetContext dd').textContent = percent == null ? '–' : percent + '%';
  const load = drawn.load || null;
  sheet.querySelector('#contextSheetCpu dd').textContent = load ? cpuText(load) : 'Unknown';
  sheet.querySelector('#contextSheetMemory dd').textContent =
    load && load.memory_mb != null ? memoryText(load.memory_mb).replace(' RAM', '') : 'Unknown';
  const row = document.getElementById('contextSheetCredits');
  row.hidden = credits == null;
  row.querySelector('dd').textContent = credits == null ? '' : fmtCredits(credits, 2) + ' AIC';
  const note = document.getElementById('contextSheetNote');
  note.hidden = percent != null && !drawn.stale && !drawn.estimated;
  note.textContent = percent == null ? 'Unknown: ' + (drawn.why || NOT_REPORTED) + '.'
    : drawn.stale ? 'Last seen value: there is no current reading.'
      : 'Estimated from Copilot’s last request: the terminal is too narrow to show its own figure.';
  if (!sheet.open) sheet.showModal();
}

export function wireContextRing() {
  if (!els.contextRing) return;
  bindLongPressHint(els.contextRing);
  els.contextRing.addEventListener('click', openContextSheet);
  const sheet = document.getElementById('contextSheet');
  if (sheet) {
    const close = function () { if (sheet.open) sheet.close(); };
    document.getElementById('contextSheetClose').addEventListener('click', close);
    document.getElementById('contextSheetDone').addEventListener('click', close);
  }
}
