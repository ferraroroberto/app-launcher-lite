/* The "Glance" UI kit: the shared parts every tab
 * moves onto, so one fact is drawn one way everywhere.
 *
 *   chip()          one chip in four tones, for exceptions only
 *   avatar()        a 36px squircle holding a glyph, with an alive badge
 *   sessionRowMeta() the session row's one meta line, fitted to its width
 *   statusMark()     the mark between a row's text and its kebab
 *   sessionStatusBits() a session's Board status + age, the same words on every tab
 *
 * The tone map, used on every tab:
 *   neutral    normal or a plain fact (detached, paused, stale)
 *   accent     interactive or in progress (in progress, building)
 *   attention  needs you soon or ahead of plan (needs you, due, uncommitted)
 *   danger     broken or failed (failed, down, stalled)
 * A normal state gets no chip at all. Success is never a chip: green is only
 * the avatar's alive badge (and history marks such as run outcomes).
 *
 * Imports nothing that touches the DOM at load time, so the usage meter
 * (which builds on this) stays importable under plain Node for its tests.
 */

import { icon } from '../_vendored/shell/icons/icons.js';
import { fmtDuration } from '../shared/format.js';
import { isStatus, statusMark as sharedStatusMark } from '../_vendored/controls/action-row/status-mark.js';

export const CHIP_TONES = ['neutral', 'accent', 'attention', 'danger'];

// `extraClass` is a hook for tests and callers, never a second style: every
// chip is drawn by `.chip[data-tone]` alone.
export function chip(text, tone, extraClass) {
  const el = document.createElement('span');
  el.className = 'chip' + (extraClass ? ' ' + extraClass : '');
  el.dataset.tone = CHIP_TONES.indexOf(tone) >= 0 ? tone : 'neutral';
  el.textContent = text;
  return el;
}

// A normal state, said as a plain word at the end of an action-row's meta line:
// a chip marks an exception, so a row where nothing is wrong wears none.
export function stateWord(text, extraClass) {
  const el = document.createElement('span');
  el.className = 'action-row-meta-tail' + (extraClass ? ' ' + extraClass : '');
  el.textContent = text;
  return el;
}

// badge: 'alive' (green, the process is up), 'down' (red, it should be up
// but is not), 'crown' (the fleet chief, instead of the alive badge), or
// anything else for no badge (not running). `glyph` is an element (a brand
// mark) or a sprite glyph name.
export function avatar(glyph, badge, extraClass) {
  const el = document.createElement('span');
  el.className = 'avatar' + (extraClass ? ' ' + extraClass : '');
  if (typeof glyph === 'string') {
    el.insertAdjacentHTML('beforeend', icon(glyph, 'avatar-glyph'));
  } else if (glyph) {
    glyph.classList.add('avatar-glyph');
    el.appendChild(glyph);
  }
  if (badge === 'alive' || badge === 'down' || badge === 'crown') {
    const dot = document.createElement('span');
    dot.className = 'avatar-badge';
    dot.dataset.badge = badge;
    if (badge === 'crown') {
      // `board-chief-crown` is the hook both tabs' chief tests key on.
      dot.classList.add('board-chief-crown');
      dot.innerHTML = icon('crown');
      dot.title = 'Fleet chief';
    } else {
      dot.title = badge === 'alive' ? 'Running' : 'Down';
    }
    el.appendChild(dot);
  }
  el.dataset.badge = badge || 'none';
  return el;
}

// A session's Board status words (shared here so
// the Board's rows and the Code tab's read one table). The hook-written
// needs-you is split server-side into caller-actionable values
// (src/board/transcript.py::_refine_waiting_status, and for Copilot
// src/board/copilot_status.py, which adds turn-failed), the raw "needs-you"
// string itself never reaches a card's status field. tool-pending is a
// pending ordinary tool_use, genuinely ambiguous between "still executing" and
// "permission-gated", so it renders as an ambient working-ish state. `cls` is
// the Board row's state hook; no rule colours it, status is plain meta.
const STATUS_META = {
  working: { text: 'working', cls: 'is-working' },
  'tool-pending': { text: 'running', cls: 'is-tool-pending' },
  'waiting-on-task': { text: 'waiting on task', cls: 'is-waiting-on-task' },
  stalled: { text: 'stalled', cls: 'is-stalled' },
  'awaiting-decision': { text: 'awaiting decision', cls: 'is-awaiting-decision' },
  'awaiting-input': { text: 'needs you', cls: 'is-awaiting-input' },
  'turn-failed': { text: 'turn failed', cls: 'is-turn-failed' },
  'idle-finished': { text: 'finished', cls: 'is-idle-finished' },
  idle: { text: 'idle', cls: 'is-idle' },
  unknown: { text: '', cls: 'is-unknown' },
};

// The chief's Stop-hook status sits in the needs-you family for nearly all
// of its life between dispatches and the server already routes it out
// of Your turn (build_board's _is_chief_card carve-out). "Resting state" means:
// idle/idle-finished/awaiting-input/awaiting-decision are
// all ordinary waiting for a long-lived chat session, so they get the same
// "standing by" label. stalled is deliberately excluded: a chief dispatch
// outstanding this long is a real anomaly, not something to hide behind a
// benign label.
const CHIEF_STANDING_BY_STATUSES = new Set(['idle', 'idle-finished', 'awaiting-input', 'awaiting-decision']);
const CHIEF_STANDING_BY_META = { text: 'standing by', cls: 'is-idle' };

// The statuses that mean the agent still holds the turn
// (src/team_os/live_state.py's set, so Code and Team OS never disagree).
const IN_TURN_STATUSES = new Set(['working', 'tool-pending', 'waiting-on-task']);
// At the prompt with nothing pending: no mark.
const UNMARKED_STATUSES = new Set(['idle']);

// The status mark (statusMark()) a session's Board status asks for:
// 'running', 'waiting' (the turn ended and it waits for the owner), '' when
// idle, or 'unknown' when the status could not be established, which is never
// drawn as idle. The chief's "standing by" is idle.
export function sessionMarkState(status, chief) {
  if (IN_TURN_STATUSES.has(status)) return 'running';
  if (UNMARKED_STATUSES.has(status) || (chief && CHIEF_STANDING_BY_STATUSES.has(status))) return '';
  return status !== 'unknown' && Object.prototype.hasOwnProperty.call(STATUS_META, status)
    ? 'waiting' : 'unknown';
}

// The status mark of the Team OS conversation rows and the Code tab's session
// rows: the vendored one, plus the pause of a session at its prompt, which it
// does not draw. An unknown names what could not be read.
const MARK_WORDS = { unknown: 'Couldn’t check for a running session', stopping: 'Quitting' };
const APP_MARKS = { idle: { label: 'Idle', glyph: 'pause' } };

export function isMarkState(state) {
  return Object.prototype.hasOwnProperty.call(APP_MARKS, state) || isStatus(state);
}

// The mark for one of those states, or null for any other ('none', '').
export function statusMark(state) {
  if (!isMarkState(state)) return null;
  const own = APP_MARKS[state];
  if (!own) return sharedStatusMark(state, MARK_WORDS[state]);
  const mark = document.createElement('span');
  mark.className = 'action-row-status';
  mark.dataset.status = state;
  mark.setAttribute('role', 'img');
  mark.setAttribute('aria-label', own.label);
  mark.title = own.label;
  mark.innerHTML = icon(own.glyph);
  return mark;
}

// { text, cls } for a Board status; `chief` applies the standing-by label.
export function sessionStatusMeta(status, chief) {
  return chief && CHIEF_STANDING_BY_STATUSES.has(status)
    ? CHIEF_STANDING_BY_META
    : STATUS_META[status] || STATUS_META.unknown;
}

// The "status · age" bits a session row carries after its folder: the status
// word and how long since it last did anything ("working", "9m"). One
// formatter for the Board's rows and the Code tab's. `hideStatus`
// keeps the age but drops the word, for a row that already says it as a chip
// (stalled everywhere; "needs you" on the Code tab). An unknown status (the
// Code tab's placement could not be worked out) yields nothing: no word and
// no age to guess at.
export function sessionStatusBits(status, ageSeconds, opts) {
  const p = sessionStatusParts(status, ageSeconds, opts);
  return [p.status, p.age].filter(Boolean);
}

// The same two bits kept apart, for a row that puts the age (a figure) in
// the meta tail and the word with the other words.
export function sessionStatusParts(status, ageSeconds, opts) {
  const o = opts || {};
  if (status == null) return { status: '', age: '' };
  const meta = sessionStatusMeta(status, !!o.chief);
  return { status: o.hideStatus ? '' : meta.text, age: fmtDuration(ageSeconds) };
}

// Hide each part whose `over()` says the line is too tight, in order, so a
// phone keeps what matters whole instead of cutting "up 1d 4h" to "up 1".
// Re-measured on every width change (rotation, the keyboard). A hidden part
// leaves the line's own width alone, so hiding it cannot re-trigger the
// observer. Without ResizeObserver every part simply stays.
function fitMetaParts(metaText, steps) {
  if (typeof ResizeObserver !== 'function') return;
  new ResizeObserver(function () {
    steps.forEach(function (st) { st.part.hidden = false; });
    steps.forEach(function (st) { if (st.over()) st.part.hidden = true; });
  }).observe(metaText);
}

function metaOverflows(metaText) {
  return metaText.scrollWidth > metaText.clientWidth;
}

// The session row's one meta line, handed to actionRow() as `metaNode`.
//
// opts: metaHead (leading text, the folder) and metaModel (shown right after
// it and dropped second when the line is too narrow), meta (text), metaTail
// (figures that end the line: a string or an array, e.g. ["9m", "up 1d 4h"]),
// each in the vendored `.action-row-meta-tail` so the ellipsis never cuts
// one, chips (elements).
export function sessionRowMeta(opts) {
  // One line: the plain meta ellipsizes, the figures and chips after it never
  // do, so an exception or an age is never the part a phone cuts.
  const meta = document.createElement('span');
  meta.className = 'action-row-meta srow-meta';
  if ((opts.chips || []).length) meta.classList.add('has-chips');
  const metaText = document.createElement('span');
  metaText.className = 'action-row-meta-text srow-meta-text';
  const tails = [].concat(opts.metaTail || []).filter(Boolean);
  if (opts.metaHead && opts.metaModel) {
    // Folder, model, status: a phone cuts the folder first (it ellipsizes, the
    // rest stays whole), then drops the model, so a long folder never costs
    // the status.
    metaText.classList.add('srow-meta-text--split');
    const head = document.createElement('span');
    head.className = 'srow-meta-head';
    head.textContent = opts.metaHead;
    const rest = document.createElement('span');
    rest.className = 'srow-meta-rest';
    const model = document.createElement('span');
    model.className = 'srow-meta-model';
    model.textContent = ' · ' + opts.metaModel;
    rest.appendChild(model);
    rest.appendChild(document.createTextNode(opts.meta ? ' · ' + opts.meta : ''));
    metaText.appendChild(head);
    metaText.appendChild(rest);
    fitMetaParts(metaText, [{ part: model, over: function () { return metaOverflows(metaText); } }]);
  } else {
    metaText.textContent = [opts.metaHead, opts.meta].filter(Boolean).join(' · ');
  }
  meta.appendChild(metaText);
  tails.forEach(function (t) {
    const el = document.createElement('span');
    el.className = 'action-row-meta-tail';
    el.textContent = t;
    meta.appendChild(el);
  });
  (opts.chips || []).forEach(function (c) { meta.appendChild(c); });
  return meta;
}

// What a session's Board placement says it needs from the user, so
// the Code tab's rows and header speak the Board's status vocabulary. The
// server routes each session with the Board's own logic and sends the
// result on the sessions poll (`board_column`, `board_status`):
//   'stalled'    in Your turn because it stalled (danger)
//   'needs-you'  in Your turn otherwise: awaiting a decision or input
//   ''           anything else: working, idle, or not known
// An unknown placement (null) is never turned into "needs you".
export function sessionAttention(s) {
  if (!s || s.board_column !== 'your_turn') return '';
  return s.board_status === 'stalled' ? 'stalled' : 'needs-you';
}

// The chip for that state, or null when there is no exception to show.
export function attentionChip(s) {
  const att = sessionAttention(s);
  if (att === 'stalled') return chip('stalled', 'danger', 'session-attention');
  if (att === 'needs-you') return chip('needs you', 'attention', 'session-attention');
  return null;
}
