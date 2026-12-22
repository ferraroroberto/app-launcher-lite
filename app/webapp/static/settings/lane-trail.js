/* Settings > Diagnostics: the lane wake trail (GET /api/lane-wake-trail).
 *
 * One entry per chief-managed lane of the Window picker's choice: why it last sat idle (A, a
 * turn end was not published; B, published and handled, then a wait; unknown),
 * and its newest turn ends. Kept to three short lines a lane, so all of them
 * fit one phone screenshot.
 */
import { els } from '../state.js';
import { jsonApi } from '../api.js';
import { fmtDuration } from '../shared/format.js';

const RING = { rang: 'rang', none: 'no ring', failed: 'ring failed', unknown: 'ring unknown' };
const CHIEF = { handled: 'handled', claimed: 'claimed', none: 'no chief turn' };

function long(seconds) {
  return fmtDuration(seconds, { granular: true });
}

function turnText(turn) {
  // The PC's own clock, as the logs are stamped.
  let text = turn.at.slice(11, 16) + ' ' + turn.verdict;
  if (turn.since_s != null) text += ' (' + turn.since_s + 's)';
  if (turn.late_s != null) text += ', published ' + long(turn.late_s) + ' later';
  const ring = RING[turn.ring] + (turn.ring_why ? ' (' + turn.ring_why + ')' : '');
  return [text, turn.ring && ring, CHIEF[turn.chief]].filter(Boolean).join(', ');
}

function row(parts) {
  const li = document.createElement('li');
  li.append(...parts.map(function (part) {
    const div = document.createElement('div');
    div.textContent = part.text;
    if (part.muted) div.className = 'muted';
    return div;
  }));
  return li;
}

function laneRow(lane) {
  const since = lane.ended || (lane.idle_s == null ? '' : long(lane.idle_s) + ' since last turn end');
  const turns = lane.turns.map(turnText);
  if (lane.earlier) turns.push(lane.earlier + ' earlier');
  return row([
    { text: [lane.lane, since].filter(Boolean).join(' · ') },
    { text: lane.cause + ': ' + lane.why },
    { text: turns.join(' · '), muted: true },
  ].filter(function (part) { return part.text; }));
}

// "last hour": the picker's own words for a window, so the two always agree.
function windowName(minutes) {
  const option = Array.from(els.diagnosticsWindow.options).find(function (o) {
    return Number(o.value) === minutes;
  });
  return option ? option.text.toLowerCase() : 'last ' + minutes + ' minutes';
}

function trailRows(trail) {
  const rows = [row([{
    text: 'Built at ' + trail.built_at.slice(11, 16) + ', covering the ' + windowName(trail.minutes) + '.',
    muted: true,
  }])];
  const unread = trail.unreadable.join(', ');
  if (unread) rows.push(row([{ text: 'Not readable: ' + unread + '.' }]));
  rows.push(...trail.lanes.map(laneRow));
  if (trail.more) rows.push(row([{ text: trail.more + ' older lanes not shown.', muted: true }]));
  if (!trail.lanes.length) {
    rows.push(row([{ text: unread ? 'Lanes unknown.' : 'No lane turns in this window.', muted: true }]));
  }
  return rows;
}

let lastRead = null;
let asked = 0;

// A failed read says so, and when one last worked: an empty list would claim
// no lane was missed.
function failedRow(exc) {
  const why = exc && exc.status ? 'the launcher returned an error (HTTP ' + exc.status + ').' : 'the launcher did not answer.';
  const last = lastRead
    ? 'Last read at ' + lastRead.built_at.slice(0, 16).replace('T', ' ') + ', covering the ' + windowName(lastRead.minutes) + '.'
    : 'Not read since this page was opened.';
  return row([{ text: 'Not known: ' + why, muted: true }, { text: last, muted: true }]);
}

export async function loadLaneTrail(list) {
  const mine = ++asked;
  let rows;
  try {
    const trail = await jsonApi('/api/lane-wake-trail?minutes=' + els.diagnosticsWindow.value);
    rows = trailRows(trail);
    lastRead = trail;
  } catch (exc) {
    rows = [failedRow(exc)];
  }
  // The window was changed again meanwhile: the newer read owns the list.
  if (mine === asked) list.replaceChildren(...rows);
}
