/* Live now: one row per session running in a Team OS folder, above the skills,
 * read from the session host so a session shows before its conversation is
 * captured. A tap opens its session view; its kebab renames it, the same
 * rename as everywhere else, which also titles its conversation. A host that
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
import { liveMark } from './team-os-history.js';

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
  });
  row.li.querySelector('.action-row-main').dataset.track = 'team-os.live-row';
  const menuEl = menu.attach(s.session_id, row.kebab, [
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
    return [s.session_id, liveTitle(s), s.state, fmtDuration(s.age_seconds)];
  })];
});

async function read() {
  // Idle under the session view, which covers the group on a phone.
  if (state.tab !== 'teamos' || state.sessionView || !els.teamOsRunning) return;
  try {
    const body = await jsonApi('/api/team-os/live');
    draw({ available: body.available === true, sessions: body.sessions || [] });
  } catch (exc) {
    logPollFailure('team-os live sessions fetch failed', exc);
    draw({ available: false, sessions: [] });
  }
}

export function refreshLiveNow() {
  if (poll) poll.kick();
}

export function wireLiveNow() {
  poll = startPoll(read, POLL_MS, { activeWhile: function () { return state.tab === 'teamos'; } });
  poll.kick();
}
