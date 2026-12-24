/* Publish all: one confirmation for every linked app that is behind, then a
 * progress sheet while they run one at a time.
 *
 * The sheet opens on the plan (team-mirror-plan.js): each app's commits and the
 * team changes its publish replaces, said plainly because they are other
 * people's commits. One confirm runs them in order: a fresh check, then a
 * merging publish that replaces the team's changes. The server re-runs every
 * check, so a privacy match stops that app's publish and the run goes on; it is
 * never published over from here. A transport error is tried once more, after
 * the other apps. The sheet keeps the results and a summary
 * until Close, which reads the list again.
 */

import { jsonApi, toast } from '../api.js';
import { chip } from '../widgets/glance.js';
import { ensureTerminalToken, terminalJsonApi } from '../shell/webauthn.js';
import {
  STEP_CHIP, afterCheck, afterPublish, nothingReason, planRows, rowLine, runWithRetry, tally,
} from './team-mirror-plan.js';
import { safeUrl } from '../_vendored/data/safe-link/safe-link.js';

const TOTAL_WORDS = {
  merged: 'Merged', current: 'Already up to date', open: 'Request open', skipped: 'Skipped', failed: 'Failed',
};

// `items` is the plan the sheet opened on, each {project, status, step, reason, url}.
// `planned` holds the plan for its confirm, `running` while the apps run, and
// `finished` from the end of a run until its sheet closes.
const run = { planned: false, running: false, finished: false, items: [], done: 0 };
let host = null;

function el(id) {
  return document.getElementById(id);
}

function itemLine(item) {
  const li = document.createElement('li');
  li.dataset.id = item.project;
  li.dataset.step = item.step;
  const name = document.createElement('span');
  name.className = 'git-sync-name';
  name.textContent = item.project;
  const c = STEP_CHIP[item.step];
  li.append(name, chip(c[0], c[1]));
  const why = document.createElement('span');
  why.className = 'git-sync-reasons';
  why.textContent = rowLine(item);
  li.appendChild(why);
  if (item.url) {
    const a = document.createElement('a');
    a.className = 'reference-pill';
    a.href = safeUrl(item.url);
    a.target = '_blank';
    a.rel = 'noopener';
    a.textContent = 'Open the request';
    li.appendChild(a);
  }
  return li;
}

function renderTotals() {
  const list = el('teamMirrorAllSummary');
  list.replaceChildren(...tally(run.items.map(function (i) { return { project: i.project, key: i.step }; }))
    .map(function (t) {
      const li = document.createElement('li');
      li.dataset.summary = t.key;
      const label = document.createElement('span');
      label.className = 'git-sync-name';
      label.textContent = TOTAL_WORDS[t.key];
      const names = document.createElement('span');
      names.className = 'git-sync-reasons';
      names.textContent = t.names.join(', ');
      li.append(label, chip(String(t.count), STEP_CHIP[t.key][1]), names);
      return li;
    }));
  list.hidden = false;
}

function render() {
  const n = run.items.length;
  const replaced = run.items.filter(function (i) { return i.status.team_changes; }).length;
  const intro = el('teamMirrorAllIntro');
  if (run.planned) {
    intro.textContent = 'Each app is checked again, published and merged, one at a time, so the counts can change.' +
      ' An app the privacy scan stops is skipped and never published over.';
  } else if (run.running) {
    intro.textContent = 'Publishing ' + Math.min(run.done + 1, n) + ' of ' + n + '. You can close this sheet; the run goes on.';
  } else {
    intro.textContent = 'Done: ' + n + (n === 1 ? ' app' : ' apps') + ' run.';
  }
  const warn = el('teamMirrorAllWarn');
  warn.hidden = !run.planned || !replaced;
  warn.textContent = 'Replacing the team\'s changes overwrites commits other people made on the team repo (' +
    replaced + (replaced === 1 ? ' app' : ' apps') + ').';
  el('teamMirrorAllList').replaceChildren(...run.items.map(itemLine));
  if (run.finished) renderTotals();
  else el('teamMirrorAllSummary').hidden = true;
  const btn = el('teamMirrorAllGo');
  if (run.finished) btn.dataset.track = 'team-mirror-all.done';
  else btn.dataset.track = 'team-mirror-all.confirm';
  btn.textContent = run.finished ? 'Close' : run.running ? 'Publishing…' : 'Publish all';
  btn.disabled = run.running;
}

function step(item, next, extra) {
  item.step = next;
  Object.assign(item, extra || {});
  render();
  host.changed();
}

// One try at one app. A retry keeps the row on its `retrying` chip.
async function runOne(item, again) {
  if (!again) step(item, 'checking');
  let status = null;
  try {
    status = await jsonApi('/api/team-mirror-status/' + encodeURIComponent(item.project) + '?refresh=1');
    host.setStatus(item.project, status);
  } catch (_) {
    // afterCheck names the missing answer.
  }
  const checked = afterCheck(status);
  if (checked.end) return checked.end;
  if (!again) step(item, 'publishing');
  try {
    const r = await terminalJsonApi('/api/team-mirror/' + encodeURIComponent(item.project) + '/publish',
      { method: 'POST', body: { mode: 'merge', confirm_team_changes: true } });
    return afterPublish(r);
  } catch (exc) {
    return { key: 'failed', reason: exc.message || 'the publish failed', transport: !!(exc.body && exc.body.transport) };
  }
}

async function start() {
  run.planned = false;
  run.running = true;
  run.done = 0;
  render();
  host.changed();
  try {
    // The passkey once, up front, so no app waits on a ceremony mid-run.
    await ensureTerminalToken();
  } catch (exc) {
    run.items.forEach(function (i) { i.step = 'failed'; i.reason = 'not signed in: ' + (exc.message || 'passkey refused'); });
  }
  // A failed sign-in has already ended every row, so none is left to run.
  const waiting = run.items.filter(function (i) { return i.step === 'waiting'; });
  run.done = run.items.length - waiting.length;
  await runWithRetry(waiting, runOne, function (item, next, extra) {
    if (next !== 'retrying') run.done += 1;
    step(item, next, extra);
  });
  run.running = false;
  run.finished = true;
  render();
  host.changed();
  const sheet = el('teamMirrorAllSheet');
  if (!sheet.open) {
    const t = tally(run.items.map(function (i) { return { project: i.project, key: i.step }; }));
    const bad = t.some(function (x) { return x.key !== 'merged' && x.key !== 'current'; });
    toast('Publish all: ' + t.map(function (x) { return TOTAL_WORDS[x.key].toLowerCase() + ' ' + x.count; }).join(' · '),
      bad ? 'warn' : 'ok', { action: { label: 'Report', onClick: function () { if (!sheet.open) sheet.showModal(); } } });
    host.reload();
  }
}

// The card's button. Every tap shows something: the running sheet, the plan, or
// one line on why there is nothing to run.
function onTap() {
  const sheet = el('teamMirrorAllSheet');
  if (run.running) {
    if (!sheet.open) sheet.showModal();
    toast('Publish all is already running: ' + run.done + ' of ' + run.items.length + ' done', '');
    return;
  }
  const rows = planRows(host.rows());
  if (!rows.length) {
    toast(nothingReason(host.rows(), host.checking(), host.unread()), '');
    return;
  }
  run.planned = true;
  run.finished = false;
  run.items = rows.map(function (r) { return { project: r.project, status: r.status, step: 'waiting' }; });
  render();
  sheet.showModal();
}

// For the card's button: whether a run is out, and how far it is.
export function publishAllProgress() {
  return { running: run.running, done: run.done, total: run.items.length };
}

// `h` lends the card's state: rows(), checking(), unread(), setStatus(name, s),
// changed() (redraw the card's summary) and reload() (read the list again).
export function wirePublishAll(h) {
  host = h;
  const sheet = el('teamMirrorAllSheet');
  el('teamMirrorAllClose').addEventListener('click', function () { sheet.close(); });
  el('teamMirrorAllGo').addEventListener('click', function () {
    if (run.planned) start();
    else if (run.finished) sheet.close();
  });
  // Closing a finished run, by either button or Escape, reads the list again.
  sheet.addEventListener('close', function () {
    run.planned = false;
    if (run.finished) {
      run.finished = false;
      host.reload();
    }
  });
  el('teamMirrorPublishAll').addEventListener('click', onTap);
}
