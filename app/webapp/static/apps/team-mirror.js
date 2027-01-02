/* The Team mirrors card on the Code tab and its Link and Publish sheets
 * (Publish all's sheet is team-mirror-publish-all.js).
 *
 * The server owns every rule (src/team_mirror/): the card lists what
 * GET /api/team-mirror says, the Link sheet saves a link, and the Publish
 * sheet shows a preview and publishes. A publish re-runs every check on the
 * server, so nothing the page shows is trusted there. The text a privacy
 * finding matched is shown in the Publish sheet and nowhere else. The list is what the
 * server has saved, so every row shows at once; the rows that are due are then
 * checked one by one, each fetching its team repo. The card reads only while
 * it is open.
 */

import { apiFailToast, jsonApi, toast } from '../api.js';
import { actionRow } from '../widgets/action-rows.js';
import { syncFolds } from '../widgets/list-filter.js';
import { chip, stateWord } from '../widgets/glance.js';
import { setAsyncState } from '../widgets/async-state.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { plural, agoText } from '../shared/format.js';
import { ensureTerminalToken, terminalJsonApi } from '../shell/webauthn.js';
import { startPoll } from '../_vendored/data/poll/poll.js';
import { setSwitch, switchEl } from '../_vendored/controls/switch/switch.js';
import { originWords, rowState, sinceWords } from './team-mirror-state.js';
import { planRows } from './team-mirror-plan.js';
import { publishAllProgress, wirePublishAll } from './team-mirror-publish-all.js';
import { safeUrl } from '../_vendored/data/safe-link/safe-link.js';

const LIST_PATH = '/api/team-mirror';
// The list read fetches nothing, so a short spacing only keeps the ages current
// and picks up a row soon after it falls due.
const POLL_MS = 5 * 60 * 1000;
// Row checks out at once: a slow team repo holds one and the others go on.
const CHECKS_AT_ONCE = 3;
// How often a running preview is asked which step it is in.
const STEP_POLL_MS = 2000;
const TERM_LIST_DOC = 'https://github.com/ferraroroberto/app-launcher-lite/blob/main/docs/team-mirror.md#the-term-list';

const SOURCE_NAMES = { gitlab: 'GitLab', github: 'GitHub' };

const view = { rows: [], identity: null, identityError: '', refreshMinutes: 30, defaultLeaveOut: [], loaded: false };
// project -> its queued or running check; `failed` names the rows whose last
// check request got no answer.
const checks = new Map();
const failed = new Set();
const queue = [];
let running = 0;

function projectPath(name, tail) {
  return '/api/team-mirror/' + encodeURIComponent(name) + (tail || '');
}

function linkPath(name) {
  return '/api/team-mirror/links/' + encodeURIComponent(name);
}

// The row's context line, its one state (team-mirror-state.js) and age. An app
// that is current says so in plain words; any other state is a chip.
function describe(row) {
  if (!row.link) return { meta: 'Not linked · tap to link a team repo', chips: [] };
  const s = row.status || {};
  const checking = checks.has(row.project);
  const r = rowState(s, checking, failed.has(row.project));
  const tail = r.aged ? (checking ? 'checking…' : agoText(s.checked_at)) : undefined;
  return { meta: r.meta, chips: [r.pill.tone === 'accent' ? stateWord(r.pill.words) : chip(r.pill.words, r.pill.tone)], tail: tail };
}

function refreshVerb(row) {
  const btn = document.createElement('button');
  btn.dataset.track = 'team-mirror.refresh-row';
  btn.type = 'button';
  btn.className = 'icon-button action-row-verb team-mirror-row-refresh';
  btn.innerHTML = icon('refresh-cw');
  btn.title = 'Check ' + row.project + ' now';
  btn.setAttribute('aria-label', btn.title);
  btn.disabled = checks.has(row.project);
  btn.setAttribute('aria-busy', String(btn.disabled));
  btn.addEventListener('click', function () { checkRow(row.project, true); });
  return btn;
}

function rowItem(row) {
  const d = describe(row);
  const built = actionRow({
    id: row.project,
    className: 'team-mirror-item',
    title: row.project,
    userTitle: true,
    meta: d.meta,
    chips: d.chips,
    tail: d.tail,
    label: row.link ? 'Preview the publish of ' + row.project : 'Link ' + row.project + ' to a team repo',
    onMain: function () { if (row.link) openRow(row); else openLink(row); },
    trailing: row.link ? refreshVerb(row) : null,
    kebabLabel: row.link ? 'Edit the link of ' + row.project : '',
  });
  if (built.kebab) {
    built.kebab.dataset.track = 'team-mirror.edit-link';
    built.kebab.addEventListener('click', function () { openLink(row); });
  }
  return built.li;
}

// The count, Publish all and the footer, which every row's answer can move.
function renderSummary() {
  const meta = document.getElementById('teamMirrorSummaryMeta');
  const footer = document.getElementById('teamMirrorFooter');
  const all = document.getElementById('teamMirrorPublishAll');
  const behind = planRows(view.rows);
  const progress = publishAllProgress();
  meta.hidden = !behind.length;
  meta.textContent = behind.length ? String(behind.length) : '';
  // Never disabled once read: a tap with nothing to run says why.
  all.disabled = !view.loaded;
  if (progress.running) all.textContent = 'Publishing ' + Math.min(progress.done + 1, progress.total) + ' of ' + progress.total + '…';
  else all.textContent = behind.length ? 'Publish all (' + behind.length + ')' : 'Publish all';
  footer.hidden = !view.rows.some(function (r) { return r.link; });
  footer.textContent = 'A row is checked again after ' + view.refreshMinutes + ' min';
}

function blockHeading(text) {
  const li = document.createElement('li');
  li.className = 'team-mirror-block';
  const head = document.createElement('h4');
  head.className = 'overline';
  head.textContent = text;
  li.appendChild(head);
  return li;
}

// The server sends the rows block by block: linked or not, then the forge of the
// project's own origin. Each of the first two is a fold; inside it a heading goes
// where the forge changes. A source that is neither forge, or unread, is Other.
function render() {
  const host = document.getElementById('teamMirrorList');
  host.querySelectorAll('.list-fold').forEach(function (fold) {
    const linked = fold.dataset.fold === 'linked';
    const items = [];
    let block = '';
    view.rows.forEach(function (row) {
      if (!!row.link !== linked) return;
      const name = SOURCE_NAMES[row.source] || 'Other';
      if (name !== block) items.push(blockHeading(name));
      block = name;
      items.push(rowItem(row));
    });
    fold.querySelector('ul').replaceChildren(...items);
  });
  syncFolds(host, '');
  renderSummary();
}

// One row redrawn in place, so another row's answer never moves the one being tapped.
function updateRow(name) {
  const row = view.rows.find(function (r) { return r.project === name; });
  const old = document.querySelector('#teamMirrorList [data-id="' + CSS.escape(name) + '"]');
  if (row && old) old.replaceWith(rowItem(row));
  renderSummary();
}

// Queue one row's check; `refresh` asks past the server's saved row.
function checkRow(name, refresh) {
  if (checks.has(name)) return;
  const job = { name: name, refresh: refresh };
  checks.set(name, job);
  failed.delete(name);
  queue.push(job);
  updateRow(name);
  pump();
}

function pump() {
  while (running < CHECKS_AT_ONCE && queue.length) {
    const job = queue.shift();
    if (checks.get(job.name) !== job) continue;
    running += 1;
    runCheck(job).finally(function () { running -= 1; pump(); });
  }
}

async function runCheck(job) {
  let status = null;
  try {
    status = await jsonApi('/api/team-mirror-status/' + encodeURIComponent(job.name) + (job.refresh ? '?refresh=1' : ''));
  } catch (_) {
    // Said on the row itself; its last known status stays.
  }
  // A link saved or removed meanwhile dropped this job: its answer is for the old link.
  if (checks.get(job.name) !== job) return;
  checks.delete(job.name);
  const row = view.rows.find(function (r) { return r.project === job.name; });
  if (!status) failed.add(job.name);
  else if (row) row.status = status;
  updateRow(job.name);
}

async function load() {
  const state = document.getElementById('teamMirrorState');
  if (!view.loaded) setAsyncState(state, 'loading', { message: 'Reading the team mirrors…' });
  try {
    const body = await jsonApi(LIST_PATH);
    view.rows = body.projects || [];
    view.identity = body.identity;
    view.identityError = body.identity_error || '';
    view.refreshMinutes = body.refresh_minutes || 30;
    view.defaultLeaveOut = body.default_leave_out || [];
    view.loaded = true;
    if (!view.rows.length) setAsyncState(state, 'empty', { message: 'No git projects in the projects folder.' });
    else setAsyncState(state, 'ready');
    render();
    // Not under Publish all: a check would hold the project it publishes next.
    if (!publishAllProgress().running) view.rows.forEach(function (r) { if (r.link && r.status && r.status.stale) checkRow(r.project, false); });
  } catch (exc) {
    if (view.loaded) setAsyncState(state, 'stale', { message: 'Last read failed · showing the previous one' });
    else setAsyncState(state, 'error', { message: 'Could not read the team mirrors.', retry: load });
  }
}

// The card's Refresh: the list again, then every linked row past its saved status.
async function refreshAll() {
  await load();
  view.rows.forEach(function (r) { if (r.link) checkRow(r.project, true); });
}

// ------------------------------------------------------------- Link sheet

let linkRow = null;

// An unread identity is unknown, never "not set".
function authorLine() {
  const who = view.identity;
  if (who) return 'Commit author: ' + who.name + ' <' + who.email + '>, from this computer\'s git config';
  if (view.identityError) return 'Commit author: unknown, ' + view.identityError + '.';
  return 'Commit author: not set. Set git\'s global user.name and user.email on this computer first.';
}

function openLink(row) {
  linkRow = row;
  const link = row.link || {};
  document.getElementById('teamMirrorLinkApp').textContent = 'App: ' + row.project;
  document.getElementById('teamMirrorUrlInput').value = link.team_url || '';
  document.getElementById('teamMirrorBranchInput').value = link.branch || 'main';
  // A new link starts on the server's default; a saved one shows what it holds.
  const leaveOut = row.link ? link.leave_out || [] : view.defaultLeaveOut;
  document.getElementById('teamMirrorLeaveOutInput').value = leaveOut.join('\n');
  document.getElementById('teamMirrorAuthor').textContent = authorLine();
  document.getElementById('teamMirrorAccessResult').textContent = '';
  document.getElementById('teamMirrorRemove').hidden = !row.link;
  document.getElementById('teamMirrorLinkSheet').showModal();
}

function linkBody() {
  return {
    team_url: document.getElementById('teamMirrorUrlInput').value.trim(),
    branch: document.getElementById('teamMirrorBranchInput').value.trim() || 'main',
    leave_out: document.getElementById('teamMirrorLeaveOutInput').value.split('\n')
      .map(function (s) { return s.trim(); }).filter(Boolean),
  };
}

async function testAccess() {
  const out = document.getElementById('teamMirrorAccessResult');
  const btn = document.getElementById('teamMirrorTestAccess');
  btn.disabled = true;
  out.textContent = 'Testing…';
  try {
    const r = await terminalJsonApi('/api/team-mirror/test-access', { method: 'POST', body: linkBody() });
    out.textContent = r.ok ? 'The team repo answers and has that branch.' : r.error;
    out.dataset.tone = r.ok ? 'ok' : 'danger';
  } catch (exc) {
    out.textContent = exc.message || 'The test could not run.';
    out.dataset.tone = 'danger';
  } finally {
    btn.disabled = false;
  }
}

async function saveLink(event) {
  event.preventDefault();
  if (!linkRow) return;
  try {
    await terminalJsonApi(linkPath(linkRow.project), { method: 'PUT', body: linkBody() });
    document.getElementById('teamMirrorLinkSheet').close();
    toast('Linked ' + linkRow.project, 'ok');
    checks.delete(linkRow.project);
    load();
  } catch (exc) {
    apiFailToast('Could not save the link', exc);
  }
}

async function removeLink() {
  if (!linkRow) return;
  try {
    await terminalJsonApi(linkPath(linkRow.project), { method: 'DELETE' });
    document.getElementById('teamMirrorLinkSheet').close();
    toast('Removed the link of ' + linkRow.project, 'ok');
    checks.delete(linkRow.project);
    load();
  } catch (exc) {
    apiFailToast('Could not remove the link', exc);
  }
}

// ---------------------------------------------------------- Publish sheet

// `why` is what keeps Publish off while there is no preview to read it from;
// `opened` counts the sheet's openings, so a late answer for an earlier one is dropped.
// `running` is the opening whose publish is in flight (`pulling`, its pull), and
// `finished` turns the bottom button into Close once this opening's publish has ended.
const pub = {
  row: null, preview: null, why: '', opened: 0, running: null, pulling: null, finished: false,
  merge: true, confirm: false, anyway: false,
  mergeSwitch: null, confirmSwitch: null, anywaySwitch: null,
};

function fileLine(change) {
  const li = document.createElement('li');
  li.dataset.status = change.status;
  const name = document.createElement('span');
  name.className = 'git-sync-name';
  name.textContent = change.path;
  li.appendChild(name);
  const word = { A: 'added', M: 'changed', D: 'deleted' }[change.status] || change.status;
  li.appendChild(chip(word, change.status === 'D' ? 'attention' : 'neutral'));
  return li;
}

// A missing or unreadable term list: the server's one line, and where its format is described.
function termListLine(message) {
  const p = document.createElement('p');
  p.className = 'team-mirror-term-list';
  p.appendChild(chip('blocked', 'danger'));
  p.appendChild(document.createTextNode(' ' + message + ' '));
  const a = document.createElement('a');
  a.href = TERM_LIST_DOC;
  a.target = '_blank';
  a.rel = 'noopener';
  a.dataset.track = 'team-mirror-preview.term-list-doc';
  a.textContent = 'How to write the list';
  p.appendChild(a);
  return p;
}

// One finding: where it is and its line, with the match marked.
function findingLine(f) {
  const div = document.createElement('div');
  div.className = 'team-mirror-finding';
  const where = document.createElement('span');
  where.textContent = 'line ' + f.line + ' · ' + f.rule;
  const text = document.createElement('code');
  const mark = document.createElement('mark');
  mark.textContent = f.match;
  text.append(f.before, mark, f.after);
  div.append(where, text);
  return div;
}

function fileGroup(path, findings) {
  const li = document.createElement('li');
  const head = document.createElement('p');
  head.className = 'team-mirror-file';
  head.textContent = path + ' · ' + plural(findings.length, 'finding', 'findings');
  li.append(head, ...findings.map(findingLine));
  return li;
}

// The override: what goes to the team repo if the switch is on.
function anywayRow(findings) {
  const inFiles = findings.filter(function (f) { return f.in_file; });
  const files = new Set(inFiles.map(function (f) { return f.path; })).size;
  const row = document.createElement('label');
  row.className = 'team-mirror-switch-row';
  const text = document.createElement('span');
  text.textContent = 'Publish anyway: ' + plural(inFiles.length, 'finding', 'findings') + ' in ' +
    plural(files, 'file', 'files') + ' will go to the team repo';
  row.append(text, pub.anywaySwitch);
  return row;
}

// `behind` is the app's copy lagging its origin: pulling is the way out then,
// so the override is neither offered nor mentioned.
function renderScan(host, scan, behind) {
  const override = !!scan.review && !behind;
  host.replaceChildren();
  // Every new result is a new review: the switch starts off.
  pub.anyway = false;
  setSwitch(pub.anywaySwitch, false);
  // Not data-state: design.md keeps that for the five async lifecycle states.
  host.dataset.verdict = scan.state;
  const head = document.createElement('p');
  head.className = 'team-mirror-scan-head';
  if (scan.state === 'clear') {
    head.textContent = 'Privacy scan: nothing found in ' + plural(scan.scanned, 'file', 'files') + '.';
    host.appendChild(head);
    return;
  }
  const unknown = scan.unknown || {};
  const others = Object.keys(unknown).filter(function (k) { return k !== 'term-list'; });
  if (unknown['term-list']) {
    host.appendChild(termListLine(unknown['term-list']));
    if (!scan.findings.length && !others.length) return;
  }
  // The term list's line already carries the chip.
  if (!unknown['term-list']) head.appendChild(chip('blocked', 'danger'));
  const found = override
    ? ' Privacy scan found personal data. Fix these in the app and preview again, or publish anyway.'
    : ' Privacy scan found personal data. Fix these in the app, then preview again.';
  head.appendChild(document.createTextNode(scan.findings.length ? found : ' Privacy scan could not run, so nothing is published.'));
  host.appendChild(head);
  const list = document.createElement('ul');
  list.className = 'git-sync-body team-mirror-findings';
  const byFile = new Map();
  scan.findings.forEach(function (f) {
    if (!byFile.has(f.path)) byFile.set(f.path, []);
    byFile.get(f.path).push(f);
  });
  byFile.forEach(function (findings, path) { list.appendChild(fileGroup(path, findings)); });
  others.forEach(function (k) {
    const li = document.createElement('li');
    li.textContent = k + ' · ' + unknown[k];
    list.appendChild(li);
  });
  host.appendChild(list);
  if (override) host.appendChild(anywayRow(scan.findings));
}

// Every reason Publish is off, each in its own words; '' when it can be pressed.
function blockedReason() {
  if (pub.running === pub.opened) return 'a publish is running';
  if (pub.pulling === pub.opened) return 'a pull is running';
  const p = pub.preview;
  if (!p) return pub.why;
  if (p.up_to_date) return 'there is nothing to publish';
  const why = [];
  const inFiles = p.scan.findings.filter(function (f) { return f.in_file; }).length;
  if (inFiles && !(p.scan.review && pub.anyway)) why.push('the privacy scan found personal data');
  // The server scans the PR text again, so editing it is what lets Publish be pressed.
  if (p.scan.findings.length > inFiles && document.getElementById('teamMirrorPrBody').value === (p.pr_body || '')) {
    why.push('the PR text has a match to edit out');
  }
  if (Object.keys(p.scan.unknown || {}).length) why.push('the privacy scan could not run in full');
  if (p.identity_error) why.push(p.identity_error + ', preview again');
  else if (!p.identity) why.push('no commit author is set on this computer');
  if (p.needs_confirmation && !pub.confirm) why.push('the team\'s changes are not confirmed');
  if (!why.length && !p.can_publish && !p.scan.findings.length) why.push('the preview did not allow it');
  return why.join(' · ');
}

function showWhy(text) {
  const line = document.getElementById('teamMirrorPublishWhy');
  line.textContent = text ? 'Publish is off: ' + text + '.' : '';
  line.hidden = !text;
}

// The sheet's bottom button: Publish, or Close once its publish has ended, so
// the next step is where the thumb already is.
function syncPublishButton() {
  const intro = document.getElementById('teamMirrorPreviewIntro');
  intro.textContent = pub.running === pub.opened ? 'Publishing. You can close this sheet; the publish goes on.'
    : pub.finished ? 'Done.' : '';
  intro.hidden = !intro.textContent;
  const btn = document.getElementById('teamMirrorPublish');
  const why = pub.finished ? '' : blockedReason();
  const publishing = pub.running === pub.opened;
  if (pub.finished) btn.dataset.track = 'team-mirror-preview.done';
  else btn.dataset.track = 'team-mirror-preview.publish';
  if (pub.finished) btn.textContent = 'Close';
  else if (publishing) btn.textContent = 'Publishing…';
  else btn.textContent = pub.merge ? 'Publish and merge' : 'Open PR only';
  btn.disabled = !!why;
  showWhy(why);
}

function renderTeamChanges(p) {
  document.getElementById('teamMirrorTeamChanges').hidden = !p.needs_confirmation;
  const list = document.getElementById('teamMirrorTeamList');
  list.replaceChildren();
  (p.team_changes || []).forEach(function (c) {
    const li = document.createElement('li');
    li.textContent = c.sha + ' · ' + c.subject;
    list.appendChild(li);
  });
}

// The pull button, offered only when the server says a fast-forward of a clean
// checkout is possible.
function setPullButton(offered, pulling) {
  const btn = document.getElementById('teamMirrorPull');
  btn.hidden = !offered;
  btn.disabled = pulling;
  btn.textContent = pulling ? 'Pulling…' : 'Pull and preview again';
}

// The line on the app's own copy against its origin, with the pull under it.
function renderOrigin(project, origin) {
  const text = originWords(project, origin);
  document.getElementById('teamMirrorOrigin').hidden = !text;
  document.getElementById('teamMirrorOriginText').textContent = text;
  setPullButton(!!(origin && origin.can_pull), false);
}

async function pullNow() {
  const row = pub.row;
  if (!row) return;
  const opened = pub.opened;
  pub.pulling = opened;
  setPullButton(true, true);
  syncPublishButton();
  let refused = '';
  try {
    const r = await terminalJsonApi(projectPath(row.project, '/pull'), { method: 'POST' });
    if (r.outcome !== 'pulled' && r.outcome !== 'up-to-date') refused = r.reason || r.outcome;
  } catch (exc) {
    refused = exc.message || 'the pull failed';
  }
  if (pub.pulling === opened) pub.pulling = null;
  if (pub.opened !== opened) return;
  if (!refused) {
    openPreview(row);
    return;
  }
  document.getElementById('teamMirrorOriginText').textContent = 'Not pulled: ' + refused + '.';
  setPullButton(true, false);
  syncPublishButton();
}

function renderPreview(p) {
  pub.preview = p;
  document.getElementById('teamMirrorPreviewBody').hidden = false;
  const leftOut = document.getElementById('teamMirrorLeftOut');
  leftOut.hidden = !(p.left_out || []).length;
  leftOut.textContent = 'Left out: ' + (p.left_out || []).join(', ');
  const summary = document.getElementById('teamMirrorPreviewSummary');
  renderOrigin(pub.row.project, p.origin);
  if (p.up_to_date) {
    // "Already" is claimed only for a copy known not to lag.
    summary.textContent = originWords(pub.row.project, p.origin)
      ? 'The team repo matches this copy of the app.'
      : 'The team repo already matches this app.';
    document.getElementById('teamMirrorFiles').replaceChildren();
    document.getElementById('teamMirrorScan').replaceChildren();
    document.getElementById('teamMirrorTeamChanges').hidden = true;
    syncPublishButton();
    return;
  }
  summary.textContent = plural(p.changes.length, 'file changes', 'files change') + ' · ' + sinceWords(p) +
    (p.identity ? ' · as ' + p.identity.name : ' · ' + (p.identity_error || 'no commit author set on this computer'));
  const files = document.getElementById('teamMirrorFiles');
  files.replaceChildren();
  p.changes.forEach(function (c) { files.appendChild(fileLine(c)); });
  renderScan(document.getElementById('teamMirrorScan'), p.scan, !!(p.origin && p.origin.behind));
  renderTeamChanges(p);
  document.getElementById('teamMirrorPrBody').value = p.pr_body || '';
  syncPublishButton();
}

// Names the step the running preview is in on the sheet's loading line.
function followSteps(row, state, live) {
  const sheet = document.getElementById('teamMirrorPreviewSheet');
  return startPoll(async function () {
    const r = await terminalJsonApi(projectPath(row.project, '/preview-step'));
    if (live() && r.step) setAsyncState(state, 'loading', { message: r.step + '…' });
  }, STEP_POLL_MS, { activeWhile: function () { return live() && sheet.open; } });
}

// A tap on the row whose publish is still out opens that publish again, never a second preview.
function openRow(row) {
  const sheet = document.getElementById('teamMirrorPreviewSheet');
  if (pub.running !== null && pub.running === pub.opened && pub.row.project === row.project) sheet.showModal();
  else openPreview(row);
}

async function openPreview(row) {
  pub.row = row;
  const opened = ++pub.opened;
  pub.preview = null;
  pub.why = 'the preview is still running';
  pub.finished = false;
  pub.confirm = false;
  pub.merge = true;
  setSwitch(pub.mergeSwitch, true);
  setSwitch(pub.confirmSwitch, false);
  document.getElementById('teamMirrorPreviewTitle').lastChild.textContent = ' Publish ' + row.project;
  document.getElementById('teamMirrorPreviewBody').hidden = true;
  document.getElementById('teamMirrorResult').hidden = true;
  const state = document.getElementById('teamMirrorPreviewState');
  setAsyncState(state, 'loading', { message: 'Comparing with the team repo…' });
  syncPublishButton();
  document.getElementById('teamMirrorPreviewSheet').showModal();
  let running = true;
  let steps = null;
  const current = function () { return pub.opened === opened; };
  try {
    // The passkey first, so a step read never starts a second ceremony.
    await ensureTerminalToken();
    steps = followSteps(row, state, function () { return running && current(); });
    const p = await terminalJsonApi(projectPath(row.project, '/preview'), { method: 'POST' });
    running = false;
    if (!current()) return;
    setAsyncState(state, 'ready');
    renderPreview(p);
  } catch (exc) {
    running = false;
    if (!current()) return;
    pub.why = 'the preview failed';
    syncPublishButton();
    setAsyncState(state, 'error', { message: exc.message || 'Could not compare with the team repo.',
      retry: function () { openPreview(row); } });
  } finally {
    running = false;
    if (steps) steps.stop();
  }
}

// What a publish's answer means, in the sheet's words; `done` when it ended the run.
function outcome(r) {
  if (r.result === 'merged') return { text: 'Published and merged.', done: true };
  if (r.result === 'pr_opened') return { text: 'PR opened, not merged: ' + (r.note || 'the host did not merge it') + '.', done: true, url: r.url };
  if (r.result === 'merge_queued') return { text: 'MR opened, set to merge when its pipeline passes.', done: true, url: r.url };
  if (r.result === 'merge_unconfirmed') {
    return { text: 'MR opened, merge not confirmed: ' + r.note + '.', done: true, warn: true, url: r.url };
  }
  if (r.result === 'branch_pushed') return { text: 'Pushed to the branch ' + r.branch + '.', done: true };
  if (r.result === 'up_to_date') {
    if (r.origin && r.origin.state === 'unknown') {
      return { text: 'Nothing to publish from this copy. Whether it is current is unknown.', done: true, warn: true };
    }
    return { text: 'Already up to date.', done: true };
  }
  if (r.result === 'blocked') {
    const text = r.stale_review ? 'The findings changed since this preview: check them again.' : 'The privacy scan stopped the publish.';
    return { text: text, done: false };
  }
  if (r.result === 'needs_confirmation') return { text: 'The team repo changed: confirm replacing its changes.', done: false };
  return { text: r.error || 'Not published.', done: false };
}

function showResult(o) {
  const out = document.getElementById('teamMirrorResult');
  out.replaceChildren(document.createTextNode(o.text));
  if (o.url) {
    const a = document.createElement('a');
    a.className = 'reference-pill';
    a.href = safeUrl(o.url);
    a.target = '_blank';
    a.rel = 'noopener';
    a.textContent = 'Open the PR';
    out.appendChild(document.createTextNode(' '));
    out.appendChild(a);
  }
  out.hidden = false;
}

async function publishNow() {
  const row = pub.row;
  if (!row) return;
  const opened = pub.opened;
  // Closed, the toast opens the result, while the sheet still holds this publish.
  const report = function () {
    const sheet = document.getElementById('teamMirrorPreviewSheet');
    const mine = function () { return pub.opened === opened && !sheet.open; };
    return mine() ? { action: { label: 'Report', onClick: function () { if (mine()) sheet.showModal(); } } } : undefined;
  };
  pub.running = opened;
  syncPublishButton();
  const body = {
    mode: pub.merge ? 'merge' : 'pr_only',
    confirm_team_changes: pub.confirm,
    pr_body: document.getElementById('teamMirrorPrBody').value,
  };
  if (pub.anyway) body.publish_anyway = pub.preview.scan.review;
  try {
    const r = await terminalJsonApi(projectPath(row.project, '/publish'), { method: 'POST', body: body });
    const o = outcome(r);
    toast(row.project + ': ' + o.text, o.done && !o.warn ? 'ok' : 'warn', report());
    if (o.done) load();
    if (pub.opened !== opened) return;
    showResult(o);
    // The publish's own checks outrank the preview's: keep what they found.
    if (r.result === 'blocked' && r.scan) {
      renderOrigin(row.project, r.origin);
      renderScan(document.getElementById('teamMirrorScan'), r.scan, !!(r.origin && r.origin.behind));
      pub.preview = { ...pub.preview, scan: r.scan, can_publish: false, pr_body: body.pr_body };
    }
    if (r.result === 'no_identity') pub.preview = { ...pub.preview, identity: null };
    if (r.result === 'needs_confirmation') {
      pub.preview = { ...pub.preview, needs_confirmation: true, team_changes: r.team_changes };
      renderTeamChanges(pub.preview);
    }
    if (o.done) {
      pub.preview = null;
      pub.finished = true;
    }
  } catch (exc) {
    if (pub.opened === opened) showResult({ text: exc.message || 'The publish failed.' });
    apiFailToast('Publish failed', exc, report());
  } finally {
    if (pub.running === opened) pub.running = null;
    syncPublishButton();
  }
}

// Called once, on the card's first open (apps-coding.js loads this module then).
export function wireTeamMirror(card) {
  pub.mergeSwitch = switchEl(true, {
    label: 'Merge after opening the PR',
    onToggle: function (next, btn) { pub.merge = next; setSwitch(btn, next); syncPublishButton(); },
  });
  pub.mergeSwitch.dataset.track = 'team-mirror-preview.merge';
  document.getElementById('teamMirrorMergeSlot').appendChild(pub.mergeSwitch);
  pub.confirmSwitch = switchEl(false, {
    label: 'Replace the team\'s changes',
    onToggle: function (next, btn) { pub.confirm = next; setSwitch(btn, next); syncPublishButton(); },
  });
  pub.confirmSwitch.dataset.track = 'team-mirror-preview.confirm-team';
  document.getElementById('teamMirrorConfirmSlot').appendChild(pub.confirmSwitch);
  // renderScan places it under the findings, only when they can be overridden.
  pub.anywaySwitch = switchEl(false, {
    label: 'Publish anyway',
    onToggle: function (next, btn) { pub.anyway = next; setSwitch(btn, next); syncPublishButton(); },
  });
  pub.anywaySwitch.dataset.track = 'team-mirror-preview.publish-anyway';
  document.getElementById('teamMirrorPrBody').addEventListener('input', function () {
    if (pub.preview) syncPublishButton();
  });

  const linkSheet = document.getElementById('teamMirrorLinkSheet');
  const previewSheet = document.getElementById('teamMirrorPreviewSheet');
  document.getElementById('teamMirrorLinkClose').addEventListener('click', function () { linkSheet.close(); });
  document.getElementById('teamMirrorLinkForm').addEventListener('submit', saveLink);
  document.getElementById('teamMirrorTestAccess').addEventListener('click', testAccess);
  document.getElementById('teamMirrorRemove').addEventListener('click', removeLink);
  document.getElementById('teamMirrorPreviewClose').addEventListener('click', function () { previewSheet.close(); });
  document.getElementById('teamMirrorPublish').addEventListener('click', function () {
    if (pub.finished) previewSheet.close();
    else publishNow();
  });
  document.getElementById('teamMirrorRefresh').addEventListener('click', refreshAll);
  document.getElementById('teamMirrorPull').addEventListener('click', pullNow);
  wirePublishAll({
    rows: function () { return view.rows; },
    checking: function () { return new Set(checks.keys()); },
    unread: function () { return failed; },
    setStatus: function (name, status) {
      const row = view.rows.find(function (r) { return r.project === name; });
      if (row) row.status = status;
      failed.delete(name);
      updateRow(name);
    },
    changed: renderSummary,
    reload: load,
  });

  let poll = null;
  function follow() {
    if (card.open && !poll) {
      load();
      poll = startPoll(load, POLL_MS, { activeWhile: function () { return card.open; } });
    } else if (!card.open && poll) {
      poll.stop();
      poll = null;
      // A closed card starts no further check.
      queue.splice(0).forEach(function (job) { checks.delete(job.name); });
    }
  }
  card.addEventListener('toggle', follow);
  follow();
}
