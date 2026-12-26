/* The Board's "Since you last looked" card: the chief's journal, new entries
 * first.
 *
 * GET /api/board/chief-journal serves the entries newest first, each flagged
 * `new` against the owner's last look; the chief is the journal's only writer, so
 * the card only reads. It clears itself once seen: with the newest new entry on
 * screen for SEEN_DWELL_MS the look is stamped on the server (every device
 * agrees) and the entries stay painted until the Board tab is left. A message
 * to the chief or a submitted answer sheet (journal-look.js) stamps it too and
 * clears the card at once.
 *
 * Quiet by contract: no journal file keeps the card hidden, a file that
 * cannot be read is one muted line, never a toast. No new entry collapses
 * the card to that one line; the older entries stay in the journal file only.
 * The read rides the Board poll but runs at most every JOURNAL_POLL_MS.
 */

import { jsonApi } from '../../api.js';
import { actionRow } from '../../widgets/action-rows.js';
import { chip, stateWord } from '../../widgets/glance.js';
import { el } from '../../widgets/dom-utils.js';
import { agoText } from '../../shared/format.js';
import { chevron } from './chief-plan.js';
import { onLooked, stampLook } from '../journal-look.js';
import { singleFlight } from '../../shared/poll.js';
import { terminalTokenAtHand } from '../../shell/webauthn.js';

const JOURNAL_POLL_MS = 10 * 1000;
const SEEN_DWELL_MS = 3 * 1000;

// Kind -> chip tone; a kind the writer adds later reads as neutral.
const KIND_TONES = {
  merged: 'accent', dispatched: 'accent', asked: 'attention', failed: 'danger',
};

let data = null;
let readAt = 0;
let paintedSig = '';
// The last look as it stood before the card was seen on this visit to the
// Board: entries after it stay painted until the tab is left. null = no hold.
let heldSince = null;
// The newest entry a seen stamp already covers, so one batch is stamped once.
let stampedThrough = '';
let watcher = null;
let inView = false;
let dwell = 0;

function card() { return document.getElementById('boardJournal'); }

// An entry the autopilot wrote carries an `auto` chip; a note that starts with
// `would:` is a dry run, which the chip says too.
function autoChips(entry) {
  if (entry.actor !== 'autopilot') return [];
  const dry = entry.kind === 'note' && /^would:/i.test(entry.text || '');
  return [chip(dry ? 'auto · dry run' : 'auto', 'neutral', 'board-journal-auto')];
}

function journalRow(entry) {
  const open = entry.ref_url
    ? function () { window.open(entry.ref_url, '_blank', 'noopener'); }
    : null;
  const row = actionRow({
    className: 'board-item board-journal-row' + (open ? ' is-link' : ''),
    title: entry.text || entry.ref || entry.kind,
    meta: entry.ref || '',
    tail: agoText(entry.ts),
    chips: [KIND_TONES[entry.kind] ? chip(entry.kind, KIND_TONES[entry.kind], 'board-journal-kind')
      : stateWord(entry.kind, 'board-journal-kind')]
      .concat(autoChips(entry)),
    label: 'Open ' + (entry.ref || 'the entry') + ' on GitLab',
    onMain: open,
    inert: !open,
    trailing: open ? chevron('chevron-right', open) : null,
  });
  if (open) row.main.dataset.track = 'board.journal-open';
  return row.li;
}

function quietLine(text) { return el('p', 'board-journal-line muted small', text); }

// The newest new entry no seen stamp covers yet; null = nothing left to see.
function unseen() {
  if (!data || data.state !== 'ok') return null;
  return data.entries.find(function (e) { return e.new && e.ts > stampedThrough; }) || null;
}

function armDwell() {
  if (dwell || !inView || document.hidden || !unseen()) return;
  dwell = window.setTimeout(endDwell, SEEN_DWELL_MS);
}

function dropDwell() {
  window.clearTimeout(dwell);
  dwell = 0;
}

// A row under a dialog, an overlay or the tab pill is not seen: hit-test its middle.
function uncovered(row) {
  const box = row.getBoundingClientRect();
  const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
  return !!hit && row.contains(hit);
}

function endDwell() {
  dwell = 0;
  const row = card().querySelector('.board-journal-row');
  // The stamp is passkey-guarded and nobody asked for a ceremony, so it waits
  // for a token this device already holds.
  if (row && uncovered(row) && terminalTokenAtHand()) stampSeen();
  else armDwell();
}

async function stampSeen() {
  const entry = unseen();
  if (!entry) return;
  const before = stampedThrough;
  stampedThrough = entry.ts;
  if (heldSince === null) heldSince = data.last_look;
  // A failed stamp is retried by a later repaint or scroll.
  if (await stampLook()) await read.fresh();
  else stampedThrough = before;
}

// Watch the newest row: the dwell runs only while it is in the viewport.
function watch(row) {
  watcher.disconnect();
  if (row) {
    watcher.observe(row);
    armDwell();
    return;
  }
  inView = false;
  dropDwell();
}

function draw(root) {
  const state = data ? data.state : 'empty';
  root.hidden = state === 'empty' || !data;
  if (root.hidden) return;
  root.dataset.state = state;
  const count = root.querySelector('.board-journal-count');
  const body = root.querySelector('.board-journal-body');
  if (state !== 'ok') {
    count.textContent = '';
    delete root.dataset.quiet;
    body.replaceChildren(quietLine('Journal unreadable.'));
    return;
  }
  const shown = data.entries.filter(function (e) {
    return e.new || (heldSince !== null && e.ts > heldSince);
  });
  count.textContent = shown.length ? String(shown.length) : '';
  if (!shown.length) {
    root.dataset.quiet = 'true';
    body.replaceChildren(quietLine('Nothing new since you last looked.'));
    return;
  }
  delete root.dataset.quiet;
  const list = el('ul', 'card-list board-journal-list');
  list.append.apply(list, shown.map(journalRow));
  body.replaceChildren(list);
}

function paint() {
  const root = card();
  if (!root) return;
  // The age text moves with the clock, so the minute is part of the picture.
  const sig = JSON.stringify([data, heldSince, Math.floor(Date.now() / 60000)]);
  if (sig === paintedSig) return;
  paintedSig = sig;
  draw(root);
  watch(root.querySelector('.board-journal-row'));
}

// A failed read keeps what was shown: the card is quiet, and a stale entry
// list is better than a blank one.
const read = singleFlight(async function () {
  readAt = Date.now();
  let next = null;
  try {
    next = await jsonApi('/api/board/chief-journal');
  } catch (_exc) {
    next = null;
  }
  if (next) data = next;
  paint();
});

// Rides the Board poll.
export function pollJournal() {
  if (Date.now() - readAt < JOURNAL_POLL_MS) return Promise.resolve();
  return read();
}

export function wireJournal() {
  watcher = new IntersectionObserver(function (seen) {
    inView = seen[seen.length - 1].isIntersecting;
    if (inView) armDwell();
    else dropDwell();
  });
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) dropDwell();
    else armDwell();
  });
  // Leaving the Board ends the visit: what was seen is gone on the next open.
  document.addEventListener('launcher:tab', function (event) {
    if (event.detail.tab === 'board' || heldSince === null) return;
    heldSince = null;
    paint();
  });
  // A message or answer reached the chief (journal-look.js): clear at once.
  onLooked(function () {
    heldSince = null;
    return read.fresh();
  });
}
