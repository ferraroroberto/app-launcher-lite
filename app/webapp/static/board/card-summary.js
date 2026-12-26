/* What a worker's Board row says about itself: the issue it works, its
 * state, one line on what it is doing or why it stopped, what it needs
 * from the owner, and a link to its merge request.
 *
 * The server builds `card.summary` (src/board/card_summary.py) from facts it
 * can read; a row it could not establish a line for says "no summary" rather
 * than show nothing or an older turn's words. A card with no `summary` (an
 * external session, the chief) draws none of this.
 */

import { chip, stateWord } from '../widgets/glance.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { safeUrl } from '../_vendored/data/safe-link/safe-link.js';

// The statuses a person must look at, which are chips; a stall or failed turn
// is a fault. Any other status is normal and a plain word.
const STATE_TONE = {
  stalled: 'danger',
  'turn-failed': 'danger',
  'awaiting-decision': 'attention',
  'awaiting-input': 'attention',
};

// The row's title: the issue it works, else the session's own name.
export function summaryTitle(card, fallback) {
  const sum = card.summary;
  return sum && sum.ref ? sum.ref : fallback;
}

// The row's state. A summarised row says it here, as a chip only when it needs a
// person; a remembered
// Pause's chip says the lane's state instead, and any other row keeps the word in
// its meta and chips only a stall.
export function statusChip(card, text, paused) {
  if (paused) return null;
  const stalled = card.status === 'stalled';
  if (!card.summary) return stalled ? chip('stalled', 'danger', 'board-stalled-chip') : null;
  if (!text) return null;
  const tone = STATE_TONE[card.status];
  if (!tone) return stateWord(text, 'board-state-word');
  const el = chip(text, tone, 'board-state-chip');
  if (stalled) el.classList.add('board-stalled-chip');
  return el;
}

function lineEl(cls, text) {
  const el = document.createElement('span');
  el.className = cls;
  el.textContent = text;
  el.title = text;
  return el;
}

// Adds the lines under the row's meta; a card without a summary gets none.
export function appendSummary(row, card) {
  const sum = card.summary;
  if (!sum) return;
  const box = document.createElement('span');
  box.className = 'board-card-summary';
  if (sum.line) {
    const line = lineEl('board-card-line', sum.line);
    line.dataset.tone = sum.tone || 'doing';
    box.appendChild(line);
  } else {
    box.appendChild(lineEl('board-card-line is-none', 'no summary'));
  }
  if (sum.needs) box.appendChild(lineEl('board-card-needs', 'Needs you: ' + sum.needs));
  row.main.querySelector('.action-row-text').appendChild(box);
}

// The merge request's link, `null` when the lane has none. A sibling of the
// row's main button, never inside it: a link may not sit in a button.
export function mergeRequestLink(card) {
  const mr = card.summary && card.summary.mr;
  if (!mr || !mr.url) return null;
  const link = document.createElement('a');
  link.dataset.track = 'board.card-mr';
  link.className = 'icon-button action-row-verb board-card-mr';
  link.href = safeUrl(mr.url);
  link.target = '_blank';
  link.rel = 'noopener';
  link.innerHTML = icon('git-pull-request');
  const name = mr.number != null ? 'merge request !' + mr.number : 'merge request';
  link.title = 'Open the ' + name;
  link.setAttribute('aria-label', 'Open the ' + name);
  return link;
}
