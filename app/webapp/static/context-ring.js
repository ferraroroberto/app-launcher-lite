/* Context ring in the session overlay's bar.
 *
 * How full the open session's context window is, as a ring whose border
 * fills with the percentage, just before the Terminal ⇄ Chat toggle. A tap
 * opens the context sheet. A Copilot session whose footer shows the AI
 * credits it has spent gets them in a quiet label beside the ring
 * ("9% · 5.6 AIC") and as a second line on the sheet; without the figure,
 * nothing is drawn for it, never a zero. The value is the one Claude Code itself reports: the
 * server reads the fleet statusline's `NN%c` off the session's terminal
 * screen (GET /api/claude-code/sessions/{sid}/context, the same screen read
 * as Chat's plan picker). Nothing on disk names a context-window size, so
 * there is no second source to fall back on.
 *
 * Shown only while the number is known. A detached session
 * has no screen to read and is never asked; an answer without a number
 * (no statusline on screen, Claude Code's null early on and right after
 * /compact) or a failed request hides the ring rather than drawing 0%.
 *
 * Polled on its own route, never the transcript, so a window sitting on
 * Terminal still fetches no chat: once on open and on every mode
 * switch (session-overlay.js calls syncContextRing), then every
 * CONTEXT_POLL_MS while the overlay is open and the page is visible.
 */

import { els, state } from './state.js';
import { jsonApi, sessionRoute } from './api.js';
import { fmtCredits, usageTier } from './shared/format.js';
import { bindLongPressHint } from './long-press-hint.js';
import { startPoll } from './_vendored/poll/poll.js';

const CONTEXT_POLL_MS = 10000;
// Matches the <circle r="9"> in index.html. The dash length is computed
// rather than set through pathLength, which older iOS WebKit ignores for
// stroke-dasharray.
const RING_RADIUS = 9;
const RING_LENGTH = 2 * Math.PI * RING_RADIUS;

// The viewed session's poll, and the session it reads. The id also keeps a
// number read for one session from showing over another.
let poll = null;
let pollSid = null;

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

function render(percent, credits) {
  const btn = els.contextRing;
  if (!btn) return;
  if (typeof percent !== 'number' || !isFinite(percent)) {
    btn.hidden = true;
    delete btn.dataset.percent;
    delete btn.dataset.credits;
    if (els.contextRingLabel) els.contextRingLabel.hidden = true;
    return;
  }
  const hasCredits = typeof credits === 'number' && isFinite(credits);
  const filled = Math.max(0, Math.min(100, percent));
  const dash = (RING_LENGTH * filled / 100).toFixed(2);
  btn.querySelector('.context-ring-fill')
    .setAttribute('stroke-dasharray', dash + ' ' + RING_LENGTH.toFixed(2));
  // Same 60/80 tiers as every other usage figure in the app.
  const tier = usageTier(percent);
  btn.dataset.tier = tier === 'warn' || tier === 'danger' ? tier : 'normal';
  btn.dataset.percent = String(percent);
  let label = 'Context window ' + percent + '% used';
  if (hasCredits) {
    btn.dataset.credits = String(credits);
    label += ', ' + fmtCredits(credits, 2) + ' AI credits used';
  } else {
    delete btn.dataset.credits;
  }
  if (els.contextRingLabel) {
    els.contextRingLabel.hidden = !hasCredits;
    // The percent part drops on the narrowest phones (CSS): the ring and the
    // sheet still carry it, and the credits are the part the bar has no other way to show.
    els.contextRingLabel.replaceChildren();
    if (hasCredits) {
      const pct = document.createElement('span');
      pct.className = 'context-ring-pct';
      pct.textContent = percent + '% · ';
      els.contextRingLabel.append(pct, fmtCredits(credits) + ' AIC');
    }
  }
  btn.title = label;
  btn.setAttribute('aria-label', label);
  btn.hidden = false;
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
    body = null;   // unknown is not 0%: the ring hides, the next tick asks again
  }
  if (sid !== pollSid || sid !== ringTarget()) return;   // the overlay moved on meanwhile
  render(body && typeof body.percent === 'number' ? body.percent : null, body ? body.ai_credits : null);
  // A session that is gone won't come back: stop asking until it is reopened.
  if (body && body.reason === 'session_not_found') dropPoll();
}

// Called whenever the answer to "should the ring be polling, and for which
// session?" may have changed: open, mode switch, close.
export function syncContextRing() {
  const sid = ringTarget();
  if (sid !== pollSid) {
    dropPoll();
    render(null);
    if (sid) {
      pollSid = sid;
      // A session that stops having a screen to read while it is open (it
      // turned into a detached one) is asked nothing more.
      poll = startPoll(function () { return readContext(sid); }, CONTEXT_POLL_MS, {
        activeWhile: function () { return ringTarget() === sid; },
      });
    }
  }
  if (poll) poll.kick();
}

// The sheet reads what the ring last drew, so the two never disagree.
function openContextSheet() {
  const pct = els.contextRing.dataset.percent;
  if (pct == null) return;
  const sheet = document.getElementById('contextSheet');
  if (!sheet) return;
  sheet.querySelector('#contextSheetContext dd').textContent = pct + '%';
  const credits = els.contextRing.dataset.credits;
  const row = document.getElementById('contextSheetCredits');
  row.hidden = credits == null;
  row.querySelector('dd').textContent = credits == null ? '' : fmtCredits(Number(credits), 2) + ' AIC';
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
