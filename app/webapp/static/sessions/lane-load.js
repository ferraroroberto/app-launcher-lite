/* A session's share of the machine: the CPU ring and the processes behind it.
 *
 * The reading (`load` on a sessions row and on GET .../context) is the server's:
 * the hub-lite's lane figures, smoothed, with `hot` already decided. A session with
 * no `load` is unknown and gets no ring, never a 0%.
 *
 * The ring stands where a working row's spinner would: its arc is the share of
 * all the machine's cores, its number says it, and a hot lane's arc is also
 * thicker. A tap opens the lane's processes (lane-processes.js, loaded then).
 */

import { apiFailToast } from '../api.js';
import { offerReload } from '../shell/stale-chunk.js';

const RADIUS = 10.5;
const LENGTH = 2 * Math.PI * RADIUS;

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

// Draw `load` into an element holding the ring's markup.
function paintRing(el, load) {
  const percent = Math.max(0, Math.min(100, load.percent));
  el.dataset.hot = String(!!load.hot);
  el.dataset.percent = String(percent);
  el.querySelector('.lane-ring-fill').setAttribute(
    'stroke-dasharray', (LENGTH * percent / 100).toFixed(2) + ' ' + LENGTH.toFixed(2));
  el.querySelector('.lane-ring-number').textContent = String(percent);
}

function ringMarkup() {
  const circle = function (cls) {
    return '<circle class="' + cls + '" cx="12" cy="12" r="' + RADIUS + '" ' +
      'transform="rotate(-90 12 12)"></circle>';
  };
  return '<span class="lane-ring-dial" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false">' +
    circle('lane-ring-track') + circle('lane-ring-fill') +
    '</svg><span class="lane-ring-number"></span></span>';
}

// The ring that replaces a working row's mark; a button of its own, so a tap
// on it never opens the session.
export function laneRing(s, openSession, title) {
  const ring = document.createElement('button');
  ring.type = 'button';
  ring.className = 'lane-ring';
  ring.dataset.track = 'sessions.lane-ring';
  ring.innerHTML = ringMarkup();
  paintRing(ring, s.load);
  ring.title = loadText(s.load);
  ring.setAttribute('aria-label', 'Working' + (s.load.hot ? ', high CPU' : '') + '. ' +
    loadText(s.load) + '. Show processes');
  ring.addEventListener('click', function () {
    import('./lane-processes.js').catch(offerReload).then(function (m) { m.openLaneProcesses(s, openSession, title); },
      function (exc) { apiFailToast('Could not show the processes', exc); });
  });
  return ring;
}

// The chat / terminal header's ring: shown when there is a reading.
export function renderHeaderRing(el, load) {
  if (!el) return;
  el.hidden = !load;
  if (!load) return;
  if (!el.firstElementChild) el.innerHTML = ringMarkup();
  paintRing(el, load);
  el.setAttribute('aria-label', 'CPU ' + loadText(load) + (load.hot ? ', high CPU' : ''));
  el.title = loadText(load);
}
