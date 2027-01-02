/* Live now: one row per session running in a Team OS folder, above the skills,
 * read from the session host so a session shows before its conversation is
 * captured. A tap opens its session view; its kebab renames it, the same
 * rename as everywhere else, which also titles its conversation. On a touch
 * screen a row swipes right to Quit and left to Pin its saved conversation. A host that
 * cannot be asked is said, never drawn as nothing running.
 */

import { els, state } from '../state.js';
import { jsonApi, logPollFailure } from '../api.js';
import { onlyChanged, startPoll } from '../_vendored/data/poll/poll.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { avatar } from '../widgets/glance.js';
import { fmtDuration } from '../shared/format.js';
import { fetchSessions, openSession, openSessionRename, teamOsSessionTitle } from '../sessions/sessions.js';
import { liveMark, stopSessionIds, toggleConvoPin } from './team-os-history.js';
import { QUIT_SWIPE, SESSION_COMMANDS } from '../shared/session-kinds.js';
import { swipeInProgress } from '../_vendored/controls/action-row/swipe.js';

const POLL_MS = 5000;
const STATE_WORDS = { running: 'Running', waiting: 'Waiting for you', unknown: 'Status not known' };

const menu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

let poll = null;

function liveTitle(s) {
  return String(s.manual_title || '').trim() || teamOsSessionTitle(s);
}

// The sessions list's own row when it has one: it carries what the overlay needs.
function sessionOf(s) {
  const row = (state.sessions || []).find(function (x) { return x.session_id === s.session_id; });
  return Object.assign({}, s, row || {}, { manual_title: s.manual_title });
}

function openLive(s) {
  fetchSessions().catch(function () {});
  openSession(sessionOf(s));
}

function renameLive(s) {
  openSessionRename(Object.assign(sessionOf(s), { manual_title: liveTitle(s) }), refreshLiveNow);
}

// Swipe left: pin the conversation the session is on. Until a capture names it
// there is nothing to pin, and an answer that could not be had is said as such.
function pinSwipe(s) {
  const pin = s.pin;
  const spec = { label: pin && pin.pinned ? 'Unpin' : 'Pin', glyph: 'pin', tone: 'neutral' };
  if (pin) {
    spec.onCommit = function () { toggleConvoPin(pin).then(refreshLiveNow); };
  } else {
    spec.disabled = true;
    spec.reason = s.pin_unknown === false ? 'Not saved yet' : 'Not checked';
  }
  return spec;
}

function monogram(name) {
  const glyph = document.createElement('span');
  glyph.className = 'teamos-monogram';
  glyph.setAttribute('aria-hidden', 'true');
  glyph.textContent = String(name || '?').charAt(0).toUpperCase();
  return avatar(glyph, 'alive', 'teamos-avatar');
}

function liveRow(s) {
  const title = liveTitle(s);
  const open = function () { openLive(s); };
  const mark = liveMark({ live: s.state });
  if (mark) mark.addEventListener('click', open);
  const stop = function () { stopSessionIds([s.session_id]); };
  const pin = pinSwipe(s);
  const row = actionRow({
    id: s.session_id,
    className: 'teamos-session-item',
    title: title,
    meta: [
      STATE_WORDS[s.state] || STATE_WORDS.unknown,
      fmtDuration(s.age_seconds),
      title.indexOf(s.name) === 0 ? '' : s.name,
    ].filter(Boolean).join(' · '),
    metaSplit: true,
    avatar: monogram(s.name),
    label: 'Open ' + title,
    onMain: open,
    trailing: mark,
    kebabClass: 'teamos-menu-anchor',
    kebabLabel: 'Session actions',
    swipe: {
      leading: Object.assign({ onCommit: stop }, QUIT_SWIPE),
      trailing: pin,
    },
  });
  row.li.querySelector('.action-row-main').dataset.track = 'team-os.live-row';
  // The swipe actions lead: a mouse never swipes.
  const menuEl = menu.attach(s.session_id, row.kebab, [
    {
      ...SESSION_COMMANDS.quit,
      // Not `danger`: the menu would sink it below the others, and it leads.
      danger: false,
      dataset: { item: 'teamos-live-stop', track: 'team-os.live-stop' },
      onTap: stop,
    },
    {
      dataset: { item: 'teamos-live-pin', track: 'team-os.live-pin' },
      glyph: 'pin', label: pin.label, disabled: pin.disabled, hint: pin.reason, onTap: pin.onCommit,
    },
    {
      dataset: { item: 'teamos-live-open', track: 'team-os.live-open' },
      glyph: 'messages-square', label: 'Open', onTap: open,
    },
    {
      dataset: { item: 'teamos-live-rename', track: 'team-os.live-rename' },
      glyph: 'pencil', label: 'Rename', onTap: function () { renameLive(s); },
    },
  ]);
  if (menuEl) menuEl.dataset.surface = 'team.live-menu';
  return row.li;
}

function paint(body) {
  const rows = body.available ? body.sessions : [];
  els.teamOsRunning.hidden = body.available && !rows.length;
  els.teamOsLiveUnknown.hidden = body.available;
  els.teamOsLiveCount.textContent = rows.length ? '(' + rows.length + ')' : '';
  els.teamOsRunningList.replaceChildren.apply(els.teamOsRunningList, rows.map(liveRow));
  menu.endRender();
}

// An unchanged answer touches no row; an age counts in the minutes it shows.
const draw = onlyChanged(paint, function (body) {
  return [body.available, body.sessions.map(function (s) {
    return [s.session_id, liveTitle(s), s.state, fmtDuration(s.age_seconds), s.pin, s.pin_unknown];
  })];
});

async function read() {
  // Idle under the session view, which covers the group on a phone.
  if (state.tab !== 'teamos' || state.sessionView || !els.teamOsRunning) return;
  // A row under a finger, or resting open, stays; the next poll draws.
  const held = function () { return swipeInProgress(els.teamOsRunningList); };
  try {
    const body = await jsonApi('/api/team-os/live');
    if (held()) return;
    draw({ available: body.available === true, sessions: body.sessions || [] });
  } catch (exc) {
    logPollFailure('team-os live sessions fetch failed', exc);
    if (!held()) draw({ available: false, sessions: [] });
  }
}

export function refreshLiveNow() {
  if (poll) poll.kick();
}

export function wireLiveNow() {
  poll = startPoll(read, POLL_MS, { activeWhile: function () { return state.tab === 'teamos'; } });
  poll.kick();
}
