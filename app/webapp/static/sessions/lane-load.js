/* A session's share of the machine: its CPU figure and the processes behind it.
 *
 * The reading (`load` on a sessions row and on GET .../context) is the server's:
 * the hub-lite's lane figures, smoothed, with `hot` already decided. A session with
 * no `load` is unknown, never 0%.
 *
 * A Sessions row and the session view's header show the share as the same plain
 * percentage; a tap on it opens the lane's processes (lane-processes.js, loaded
 * then).
 */

import { apiFailToast } from '../api.js';
import { offerReload } from '../shell/stale-chunk.js';

export function memoryText(mb) {
  if (typeof mb !== 'number') return 'RAM unknown';
  return (mb >= 1024 ? (mb / 1024).toFixed(1) + ' GB' : Math.round(mb) + ' MB') + ' RAM';
}

// "25% of machine · 4 of 16 cores".
export function cpuText(load) {
  return load.percent + '% of machine · ' + load.cores_used + ' of ' + load.cores + ' cores';
}

// "25% of machine · 4 of 16 cores · 3.2 GB RAM", or that it is unknown.
export function loadText(load) {
  if (!load) return 'CPU and memory unknown';
  return cpuText(load) + ' · ' + memoryText(load.memory_mb);
}

// The same words for a toast: a line may break between figures, never inside one.
export function loadToastText(load) {
  const text = load ? 'CPU ' + loadText(load) : loadText(null);
  return text.split(' · ').map(function (part) { return part.replace(/ /g, '\u00a0'); }).join(', ');
}

// A lane's plain figure. A known one is a button that opens the lane's
// processes; an unknown one is a dash, never a 0%, and on a row a tap on it is
// a tap on the row.
export function laneShare(s, openSession, title) {
  const el = document.createElement(s.load ? 'button' : 'span');
  el.className = 'lane-share';
  if (!s.load) {
    el.textContent = '\u2013';
    el.title = loadText(null);
    el.setAttribute('role', 'img');
    el.setAttribute('aria-label', 'CPU unknown');
    el.addEventListener('click', function () { openSession(s); });
    return el;
  }
  el.type = 'button';
  el.dataset.track = 'sessions.lane-ring';
  el.textContent = s.load.percent + '%';
  el.title = loadText(s.load);
  el.setAttribute('aria-label', 'CPU ' + loadText(s.load) + '. Show processes');
  el.addEventListener('click', function () {
    import('./lane-processes.js').catch(offerReload).then(function (m) { m.openLaneProcesses(s, openSession, title); },
      function (exc) { apiFailToast('Could not show the processes', exc); });
  });
  return el;
}

// The session view header's figure: the row's own element, rebuilt only when
// what it says changes, so a poll never takes focus off it. A dash has nothing
// to open there, since the session is already on screen.
export function renderHeaderShare(el, session, load, title) {
  if (!el) return;
  el.hidden = !session;
  const key = session ? [session.session_id, title, loadText(load)].join(' ') : '';
  if (el.dataset.reading === key) return;
  el.dataset.reading = key;
  if (!session) {
    el.replaceChildren();
    return;
  }
  el.replaceChildren(laneShare(Object.assign({}, session, { load: load }), function () {}, title));
}
