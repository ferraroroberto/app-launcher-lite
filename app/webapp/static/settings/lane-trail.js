/* Settings > Diagnostics: the lane wake trail (GET /api/lane-wake-trail).
 *
 * One entry per chief-managed lane of the last day: why it last sat idle (A, a
 * turn end was not published; B, published and handled, then a wait; unknown),
 * and its newest turn ends. Kept to three short lines a lane, so all of them
 * fit one phone screenshot.
 */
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

function trailRows(trail) {
  const rows = [];
  const unread = trail.unreadable.join(', ');
  if (unread) rows.push(row([{ text: 'Not readable: ' + unread + '.' }]));
  rows.push(...trail.lanes.map(laneRow));
  if (trail.more) rows.push(row([{ text: trail.more + ' older lanes not shown.', muted: true }]));
  if (!trail.lanes.length) {
    rows.push(row([{ text: unread ? 'Lanes unknown.' : 'No chief lane in the last 24 hours.', muted: true }]));
  }
  return rows;
}

// A failed read says so: an empty list would claim no lane was missed.
export async function loadLaneTrail(list) {
  let rows;
  try {
    rows = trailRows(await jsonApi('/api/lane-wake-trail'));
  } catch (_) {
    rows = [row([{ text: 'Not known: the launcher did not answer.', muted: true }])];
  }
  list.replaceChildren(...rows);
}
