/* The Board's "Leftover worktrees" card: the lane worktrees that still hold
 * work, or that the sweep could not judge, for the owner to decide.
 *
 * GET /api/board/worktrees follows a Board read, at most every POLL_MS, and
 * the Board's ↻ asks for a re-read. Only `state: "ok"` makes the
 * count mean anything: an unread, unavailable or failed sweep shows "—" and
 * says why, never zero. A row's tap opens its changes; Keep and Remove sit in its ⋮
 * menu, whose header says why the tree is still here. Both are passkey-gated and send the row's
 * `mark`, so a tree that changed since it was drawn is refused, not removed.
 * The card is absent on an instance that never sweeps (`state: "off"`).
 *
 * A removal is a job on the server, one at a time, as a package sync is: the
 * list's `removal` counts it, its row says so, then holds the outcome and the
 * helper's reason until the next removal or the Board's ↻.
 */

import { apiFailToast, jsonApi, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { openChanges } from '../shell/lazy-views.js';
import { chip } from '../widgets/glance.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { startPoll } from '../_vendored/data/poll/poll.js';
import { plural, shortDate } from '../shared/format.js';

const POLL_MS = 15 * 1000;
// While a removal or a re-read runs.
const FOLLOW_MS = 1000;

const worktreeMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

// The last list read; null before the first.
let section = null;
let readAt = 0;
let inFlight = false;
// Bumped by every Keep or Remove, so a read issued before one is dropped.
let edits = 0;
let wired = false;
// Rows with a Keep or Remove still on its way, and what each says meanwhile.
const busy = new Map();
// Rows whose changes are still opening.
const opening = new Set();
let follow = null;
let drawn = '';

function day(iso) {
  const d = iso ? new Date(iso) : null;
  if (!d || isNaN(d.getTime())) return '';
  const two = function (n) { return String(n).padStart(2, '0'); };
  return shortDate(d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate()));
}

function label(item) {
  return item.number == null ? item.name : item.repo + ', #' + item.number;
}

function holds(item) {
  if (item.files == null) return 'Contents unknown';
  const parts = [];
  if (item.files > 0) parts.push(plural(item.files, 'file changed', 'files changed'));
  if (item.unpushed > 0) parts.push(plural(item.unpushed, 'unpushed commit', 'unpushed commits'));
  else if (item.ahead > 0) parts.push(plural(item.ahead, 'commit not merged', 'commits not merged'));
  if (item.unpushed == null) parts.push('commits unknown');
  return parts.join(', ') || 'No uncommitted or unpushed work';
}

function why(item) {
  let issue = 'No issue';
  if (item.number != null) {
    if (item.issue === 'closed') issue = ('Issue closed ' + day(item.closed_at)).trim();
    else issue = item.issue === 'open' ? 'Issue open' : 'Issue state unknown';
  }
  if (item.number == null) {
    const touched = day(item.last_touched);
    return issue + ', ' + (touched ? 'last touched ' + touched : 'last change unknown');
  }
  if (item.unpushed == null || item.ahead == null) return issue + ', push state unknown';
  if (item.unpushed >= item.ahead) return issue + ', nothing pushed';
  return issue + (item.unpushed === 0 ? ', pushed but not merged' : ', only partly pushed');
}

// What the second tap would destroy, said before it does.
function lossText(item) {
  if (item.files == null) return 'What this worktree holds could not be read. Everything in it is lost.';
  const lines = [];
  if (item.files > 0) lines.push('Lost for good: ' + plural(item.files, 'changed file', 'changed files') + ', never committed.');
  const commits = plural(item.unpushed, 'unpushed commit', 'unpushed commits');
  if (item.unpushed == null) lines.push('Unpushed commits could not be counted.');
  else if (item.unpushed > 0 && item.branch) lines.push(commits + ' will then exist only on the local branch ' + item.branch + '.');
  else if (item.unpushed > 0) lines.push('Lost: ' + commits + ' that no branch holds.');
  if (!lines.length) lines.push('It has no uncommitted files or unpushed commits.');
  lines.push('The folder is deleted, ignored files included.');
  return lines.join('\n');
}

function removal() {
  return (section && section.removal) || null;
}

// The id the running job is removing, or null.
function removing() {
  const run = removal();
  // Only a job still going names a current row.
  return (run && run.current) || null;
}

function following() {
  return removing() != null || !!(section && section.scanning);
}

// What the job did with one row, or null.
function resultOf(id) {
  const run = removal();
  return ((run && run.results) || []).find(function (r) { return r.id === id; }) || null;
}

async function decide(item, action, failure, done) {
  if (busy.has(item.id)) return;
  busy.set(item.id, action === 'keep' ? 'Keeping…' : 'Removing…');
  paint();
  try {
    const res = await terminalJsonApi('/api/board/worktrees/' + encodeURIComponent(item.id) + '/' + action, {
      method: 'POST', body: { mark: item.mark },
    });
    edits += 1;
    accept(res);
    if (done) toast(done, 'good', { icon: 'circle-check' });
  } catch (exc) {
    apiFailToast(failure, exc);
    readAt = 0;   // the row may have changed: the next read fetches it again
  } finally {
    busy.delete(item.id);
    paint();
  }
}

async function confirmRemove(item) {
  const ok = await confirmDialog({
    title: 'Remove ' + label(item) + '?', message: lossText(item), action: 'Remove worktree', tone: 'danger',
  });
  // The outcome comes from the job, so nothing is said yet.
  if (ok) decide(item, 'remove', 'Couldn’t remove', '');
}

function menuItems(item, locked) {
  const items = [];
  if (item.can_view) {
    items.push({ label: 'See changes', glyph: 'file-text', disabled: locked,
      dataset: { item: 'worktree-changes', track: 'board.worktree-changes' }, onTap: function () { seeChanges(item); } });
  }
  if (item.mark) {
    items.push({ label: 'Keep', glyph: 'pin', disabled: locked,
      dataset: { item: 'worktree-keep', track: 'board.worktree-keep' },
      onTap: function () { decide(item, 'keep', 'Couldn’t keep it', 'Kept. It returns if it changes'); } });
  }
  if (item.can_remove) {
    // One removal job at a time, so another row's locks this verb too.
    items.push({ label: 'Remove', glyph: 'trash-2', danger: true, disabled: locked || removing() != null,
      dataset: { item: 'worktree-remove', track: 'board.worktree-remove' }, onTap: function () { confirmRemove(item); } });
  }
  return items;
}

// What the row is doing now, or '' when it waits for the owner.
function doing(item) {
  if (removing() === item.id) return 'Removing…';
  return busy.get(item.id) || (opening.has(item.id) ? 'Opening…' : '');
}

function row(item) {
  const result = resultOf(item.id);
  const ended = result && result.reason
    ? (result.outcome === 'kept' ? 'Kept: ' : 'Not removed: ') + result.reason : '';
  const now = doing(item);
  const chips = [];
  if (item.state === 'unknown') chips.push(chip('Unknown', 'attention', 'board-worktree-unknown'));
  if (now) chips.push(chip(now, 'accent', 'board-worktree-doing'));
  const items = menuItems(item, !!now);
  const name = label(item);
  const r = actionRow({
    id: item.id,
    className: 'board-worktree',
    title: name,
    meta: ended || holds(item),
    chips: chips,
    metaSplit: true,
    label: 'See the changes in ' + name,
    onMain: function () { seeChanges(item); },
    inert: !item.can_view || !!now,
    kebabClass: 'board-worktree-kebab',
    kebabLabel: items.length ? 'Actions for ' + name : null,
  });
  if (item.can_view && !now) r.main.dataset.track = 'board.worktree-changes';
  if (ended) {
    const said = r.meta.querySelector('.action-row-meta-text');
    said.classList.add('board-worktree-outcome');
    said.title = ended;
  }
  if (r.kebab) {
    const menu = worktreeMenu.attach('worktree:' + item.id, r.kebab, items, {
      header: [why(item), item.why].filter(Boolean).join('. '),
    });
    menu.dataset.surface = 'board.worktree-menu';
  }
  return r.li;
}

// A removed tree's row, held in its old place until the next removal.
function removedRow(result) {
  return actionRow({ id: result.id, className: 'board-worktree', title: label(result), meta: 'Removed', inert: true }).li;
}

async function seeChanges(item) {
  if (opening.has(item.id)) return;
  opening.add(item.id);
  paint();
  try {
    const base = '/api/board/worktrees/' + encodeURIComponent(item.id) + '/changes';
    await openChanges({ id: item.id, name: label(item), base: base });
  } finally {
    opening.delete(item.id);
    paint();
  }
}

// The rows to draw: the list, plus the removed one held in its old place.
function rows() {
  const list = section.items.map(row);
  ((removal() && removal().results) || []).forEach(function (r) {
    if (r.outcome !== 'removed') return;
    list.splice(Math.min(r.index, list.length), 0, removedRow(r));
  });
  return list;
}

// What the job did, in one line.
function summaryText() {
  const run = removal();
  if (removing() != null) return 'You can leave this page; the removal goes on.';
  const lines = ((run && run.results) || []).map(function (r) {
    if (r.outcome === 'removed') return 'Removed ' + label(r) + '.';
    return label(r) + (r.outcome === 'kept' ? ' kept: ' : ' not removed: ') + r.reason;
  });
  if (run && run.error) lines.push(run.error);
  return lines.join(' ');
}

// The line under the rows: why the list cannot be trusted, or what it hides.
function footText() {
  if (section.state === 'unavailable') return 'Worktrees unavailable. ' + section.reason;
  if (section.state === 'unknown') return 'Worktrees unknown. ' + section.reason;
  if (section.state === 'unread') return 'Not checked yet.';
  const kept = section.kept
    ? plural(section.kept, 'kept one is', 'kept ones are') + ' hidden until it changes.' : '';
  if (section.scanning) return 'Checking the worktrees…';
  if (!section.items.length) return ('Nothing left to decide. ' + kept).trim();
  return kept;
}

function paint() {
  const root = document.getElementById('boardWorktrees');
  if (!root) return;
  root.hidden = !section || section.state === 'off';
  if (root.hidden) return;
  const signature = JSON.stringify([section.state, section.reason, section.items, section.kept,
    section.scanning, section.removal, Array.from(busy), Array.from(opening)]);
  if (signature === drawn) return;
  drawn = signature;
  const ok = section.state === 'ok';
  root.dataset.state = section.state;
  root.querySelector('.board-worktrees-count').textContent = ok ? String(section.items.length) : '—';
  const listNode = root.querySelector('.board-worktrees-list');
  listNode.replaceChildren.apply(listNode, ok ? rows() : []);
  worktreeMenu.endRender();
  const summary = root.querySelector('.board-worktrees-summary');
  summary.textContent = summaryText();
  summary.hidden = !summary.textContent;
  const line = root.querySelector('.board-worktrees-line');
  line.textContent = footText();
  line.hidden = !line.textContent;
}

async function read(refresh) {
  const issued = edits;
  inFlight = true;
  readAt = Date.now();
  let next;
  try {
    next = await jsonApi('/api/board/worktrees' + (refresh ? '?refresh=1' : ''));
  } catch (_exc) {
    // An instance known never to sweep stays without the card.
    next = section && section.state === 'off' ? section
      : { state: 'unknown', reason: 'The webapp did not answer.', items: [], kept: 0 };
  } finally {
    inFlight = false;
  }
  if (issued !== edits) return;
  accept(next);
  paint();
}

// Take a fresh list: announce a job that just ended, and follow one still going.
function accept(next) {
  const was = removing();
  section = next;
  if (was != null && removing() == null) {
    const done = resultOf(was);
    if (done) {
      const good = done.outcome === 'removed';
      toast(good ? 'Worktree removed' : (done.outcome === 'kept' ? 'Kept: ' : 'Not removed: ') + done.reason,
        good ? 'good' : 'warn', good ? { icon: 'circle-check' } : undefined);
    }
  }
  if (following() && !follow) {
    follow = startPoll(tick, FOLLOW_MS, { activeWhile: following });
  } else if (!following() && follow) {
    follow.stop();
    follow = null;
  }
}

async function tick() {
  if (!inFlight) await read(false);
}

// Called after each Board read; the first call also hears the Board's ↻.
export function pollWorktrees() {
  if (!wired) {
    wired = true;
    const refresh = document.getElementById('boardRefresh');
    if (refresh) refresh.addEventListener('click', function () { read(true); });
  }
  if (inFlight || Date.now() - readAt < POLL_MS) return;
  read(false);
}
