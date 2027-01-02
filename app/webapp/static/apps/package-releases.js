/* The Packages card's "Releases on <remote>" section: whether a second git host
 * holds each package release, and the button that sends the ones it lacks.
 *
 * The server owns every rule (src/package_sync/second_host.py and
 * second_host_publish.py); this module shows its states and asks. While the
 * settings name no second host the section says so and links to them. A publish
 * goes on on the server with its sheet (package-publish-sheet.js) and the card
 * closed: the section's button and live line open the sheet again.
 */

import { apiFailToast, jsonApi, toast } from '../api.js';
import { actionRow } from '../widgets/action-rows.js';
import { chip } from '../widgets/glance.js';
import { setAsyncState } from '../widgets/async-state.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { startPoll } from '../_vendored/data/poll/poll.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { agoText } from '../shared/format.js';
import { openSettingsAt } from '../tabs.js';
import { SEP } from './package-sync-sections.js';
import { LOST, countWords, isRunning, itemWord, itemsOf, liveWords } from './package-publish-steps.js';
import { drawPublish, drawTimed, openAbout, openPublish, publishOpen } from './package-publish-sheet.js';

const PATH = '/api/package-sync-releases';
// One release takes minutes (two builds and an upload), so the step needs no faster read.
const POLL_MS = 2000;
// Set while a publish this page started is out, so a reload opens its sheet again (apps-coding.js reads it).
const OUT_KEY = 'launcher.releasePublish';
const STATE = {
  'missing-tag': ['missing tag', 'attention'], 'missing-files': ['missing files', 'attention'],
  'different-commit': ['different commit', 'danger'], unknown: ['unknown', 'attention'],
};
// What the publisher and the server call an end; any other word is shown as it came.
const RESULT = { 'tag-only': 'tag only, no files' };

let host = null;
let body = null;
let follow = null;
let reading = null;
// The next drawing scrolls to the section: someone asked for it from elsewhere.
let show = false;

function part(name) {
  return host.querySelector('[data-part="' + name + '"]');
}

function publishing() {
  return !!body && isRunning(body.run);
}

function lacking(release) {
  return release.state === 'missing-tag' || release.state === 'missing-files';
}

// What Publish sends unasked: an older pinned release goes only by its own row's button.
function sendable() {
  return body.releases.filter(function (r) { return lacking(r) && r.latest !== false; });
}

// What Repair on the main button replaces, offered only while there is nothing to publish.
function mendable() {
  return sendable().length ? [] : body.releases.filter(function (r) { return r.repairable && r.latest !== false; });
}

// The chip of a release the running publish walks; null for any other.
function runChip(release) {
  const item = publishing() && itemsOf(body.run).find(function (i) { return i.id === release.tag; });
  const word = item && itemWord(body.run, item);
  return word ? chip(word[0], word[1]) : null;
}

// The last publish's word on a row, dropped where the check read since says otherwise.
function lastSaid(release) {
  const last = body.run.results.find(function (r) { return r.tag === release.tag; });
  if (!last || release.state === 'different-commit' || (release.state === 'in-sync') !== (last.state === 'published')) return '';
  return 'last publish: ' + (RESULT[last.state] || last.state) + (last.detail ? ' (' + last.detail + ')' : '');
}

// Publish for an older version that lacks something, Repair for one listed without digests.
function rowButton(release) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'button-surface';
  if (release.repairable) btn.dataset.track = 'package-releases.repair-one';
  else btn.dataset.track = 'package-releases.publish-one';
  btn.textContent = release.repairable ? 'Repair' : 'Publish';
  btn.setAttribute('aria-label', btn.textContent + ' ' + release.tag);
  // The rows run to the card's edges, so the button takes the same inset as their text.
  btn.style.marginInlineEnd = '10px';
  btn.disabled = publishing();
  btn.addEventListener('click', function () {
    if (release.repairable) repair([release]);
    else publish([release], [release.tag]);
  });
  return btn;
}

function releaseRow(release) {
  const pick = release.latest === false && lacking(release);
  const state = STATE[release.state] || (release.state === 'in-sync' ? null : STATE.unknown);
  const live = runChip(release);
  const made = actionRow({
    id: release.tag,
    title: release.package + ' ' + release.version,
    // What Publish settles needs no words: its button is right there.
    meta: [state ? '' : 'in sync', release.channel, release.why, release.fix && !lacking(release) ? 'to clear: ' + release.fix : '', pick ? 'older version, left out of Publish above' : '',
      lastSaid(release),
    ].filter(Boolean).join(SEP),
    chips: live ? [live] : state ? [chip(state[0], state[1])] : [],
    inert: true,
    trailing: pick || release.repairable ? rowButton(release) : null,
  });
  // A reason wraps under its chip, never cut short; set here, so the first load carries no rule for it.
  const meta = made.li.querySelector('.action-row-meta');
  const text = made.li.querySelector('.action-row-meta-text');
  if (meta) meta.style.flexWrap = 'wrap';
  if (text) Object.assign(text.style, { flexBasis: '100%', whiteSpace: 'normal' });
  return made.li;
}

function title() {
  return 'Releases on ' + (body.configured ? body.remote : 'a second git host');
}

// The button that acts: what it would send, or how far the running publish is; then a tap opens its sheet.
function renderButton() {
  const button = part('publish');
  const mend = mendable().length > 0;
  const count = sendable().length;
  if (publishing()) {
    button.textContent = 'Publishing' + (countWords(body.run) ? ' ' + countWords(body.run) : '') + '…';
    button.dataset.track = 'package-releases.open-run';
  } else if (mend) {
    button.textContent = 'Repair on ' + body.remote;
    button.dataset.track = 'package-releases.repair';
  } else {
    button.textContent = 'Publish ' + (count ? count + ' ' : '') + 'to ' + body.remote;
    button.dataset.track = 'package-releases.publish';
  }
  button.disabled = !(publishing() || mend || count);
  part('check').disabled = publishing();
}

function render() {
  host.hidden = false;
  const off = !body.configured;
  ['toolbar', 'rows'].forEach(function (name) { part(name).hidden = off; });
  part('title').textContent = title();
  part('about').setAttribute('aria-label', 'About releases on ' + (off ? 'a second git host' : body.remote));
  // `hidden` alone would lose to an inline flex.
  Object.assign(part('live').style, { display: off || !publishing() ? 'none' : 'flex', alignItems: 'center', gap: 'var(--space-sm)', minHeight: 'var(--hit-min)', marginBottom: '12px' });
  part('live').hidden = off || !publishing();
  const foot = part('foot');
  foot.hidden = off || !body.checked_at;
  if (off) {
    setAsyncState(part('state'), 'empty', {
      glyph: 'info', // the default, inbox, is not in this app's sprite and draws as a blank gap
      message: 'Second git host: unknown' + (body.why ? ', ' + body.why : '') + '.', action: 'Set it up in Settings',
      onAction: function () { openSettingsAt('releaseCheckout'); },
    });
    return;
  }
  const run = body.run;
  renderButton();
  if (publishing()) drawTimed(part('now'), liveWords(run, Date.now()));
  const status = part('state');
  if (!publishing() && (body.error || run.error)) {
    setAsyncState(status, 'error', {
      message: body.error ? 'Not checked: ' + body.error : 'The publish stopped: ' + run.error, retry: check,
    });
  } else setAsyncState(status, 'ready');
  foot.textContent = ['Checked ' + agoText(body.checked_at), body.source + ' \u2192 ' + body.remote].join(SEP);
  // The list is not read while a publish changes it, so the rows before it stay.
  if (!publishing() || body.releases.length) part('rows').replaceChildren(...body.releases.map(releaseRow));
  if (show) host.scrollIntoView({ block: 'center' });
  show = false;
  drawPublish(run, body.remote);
}

function openRun() {
  openPublish(body.run, body.remote, function () { if (!publishing()) loadReleases(false); });
}

// Open, the sheet is the report and a toast would sit under it; closed, the toast opens it.
function report(text, tone) {
  if (!publishOpen()) toast(text, tone, { action: { label: 'Report', onClick: openRun } });
}

function finished() {
  const results = body.run.results;
  if (!body.run.finished_at) report(LOST, 'warn');
  else if (body.run.error) report('The publish stopped: ' + body.run.error, 'error');
  else if (!results.length) report('Nothing to publish: it is already in sync', 'ok');
  else {
    const good = results.filter(function (r) { return r.state === 'published'; }).length;
    const skipped = results.filter(function (r) { return r.state === 'skipped'; }).length;
    const tried = results.length - skipped;
    report('Published ' + good + ' of ' + tried + ' releases to ' + body.remote
      + (skipped ? ', skipped ' + skipped + ' at another commit' : ''), good === tried && !skipped ? 'ok' : 'warn');
  }
}

// Follows a publish to its end; the path is spelled in the poll so an e2e clock can name it.
function followPublish() {
  if (follow || !publishing()) return;
  follow = startPoll(function () { return read('/api/package-sync-releases'); }, POLL_MS, { activeWhile: publishing });
}

async function read(path) {
  // A publish started before a reload counts as this page's own: its sheet opens again, or its end is said.
  const reopened = !body && localStorage.getItem(OUT_KEY);
  const was = publishing();
  const before = body;
  body = await jsonApi(path);
  // A list nobody checked while the publish runs keeps the last one's rows and age.
  if (publishing() && !body.checked_at && before) Object.assign(body, { releases: before.releases, checked_at: before.checked_at });
  render();
  if (publishing() && reopened) openRun();
  if (!publishing()) {
    localStorage.removeItem(OUT_KEY);
    if (follow) follow.stop();
    follow = null;
    if (was || reopened) finished();
  }
  followPublish();
}

// One read at a time: a check takes seconds against two hosts.
export function loadReleases(refresh) {
  if (!host || reading) return reading;
  if (!host.hidden && !publishing()) setAsyncState(part('state'), 'loading', { message: 'Checking both hosts…' });
  reading = read(PATH + (refresh ? '?refresh=1' : '')).catch(function () {
    if (!host.hidden) setAsyncState(part('state'), 'error', { message: 'Could not check the releases.', retry: check });
  }).finally(function () { reading = null; });
  return reading;
}

function check() {
  loadReleases(true);
}

async function publish(list, tags) {
  const ok = await confirmDialog({
    title: 'Publish to ' + body.remote + '?',
    message: 'Sends ' + list.map(function (r) { return r.tag; }).join(', ') + ': the missing tags, then the files, each ' +
      'checked against its tag. An existing tag is never moved.',
    action: 'Publish',
    tone: 'primary',
  });
  if (ok) await send('Publish', { tags: tags });
}

async function repair(list) {
  const ok = await confirmDialog({
    title: 'Repair on ' + body.remote + '?',
    message: 'Deletes ' + list.map(function (r) { return r.package + ' ' + r.version; }).join(' and ') + ' from the package ' +
      'registry on ' + body.remote + ', where the files have no digests, then sends the files again and reads each digest ' +
      'back. Until then that version cannot be installed from there. Nothing else is deleted.',
    action: 'Repair',
  });
  if (ok) await send('Repair', { tags: list.map(function (r) { return r.tag; }), repair: true });
}

async function send(what, asked) {
  try {
    body.run = await terminalJsonApi('/api/package-sync/publish-releases', { method: 'POST', body: asked });
  } catch (exc) {
    apiFailToast(what + ' did not start', exc);
    return;
  }
  localStorage.setItem(OUT_KEY, '1');
  render();
  openRun();
  followPublish();
}

// The card, open, read again and scrolled to its releases.
function openCard() {
  const card = document.getElementById('packageSyncCard');
  document.getElementById('gitSyncSheet').close();
  show = true;
  card.open = true; // its first open loads the card, which reads the releases itself
  loadReleases(false);
}

// Offered where the package source was just synced: a button on its row of the Sync
// all report, or, after its own pull, the toast that says how the pull went.
export function offerCheck(result, li) {
  const label = 'Check releases';
  if (!li) {
    toast(result.outcome === 'pulled' ? 'Pulled ' + result.commits + (result.commits === 1 ? ' commit' : ' commits') + ' into ' + result.name
      : result.name + ' is already up to date', 'ok', { action: { label: label, onClick: openCard } });
    return;
  }
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'button-surface';
  btn.dataset.track = 'git-sync.check-releases';
  btn.textContent = label;
  btn.addEventListener('click', openCard);
  li.querySelector('.git-sync-name').style.flex = '1'; // the chip stays by the button
  li.append(btn);
}

export function wireReleases(section) {
  host = section;
  // security-exempt: constant markup and the app's own icon(); no outside value
  host.innerHTML = '<div data-part="head"><h3 data-part="title" class="overline"></h3>' +
    '<button data-part="about" data-track="package-releases.about" type="button" class="icon-button">' + icon('info') + '</button></div>' +
    '<div data-part="toolbar" class="card-toolbar">' +
    '<button data-part="publish" data-track="package-releases.publish" type="button" class="button-surface" disabled></button>' +
    '<button data-part="check" data-track="package-releases.check" type="button" class="button-surface git-refresh-btn">' +
    icon('refresh-cw') + ' Check</button></div>' +
    '<div data-part="live" hidden><span class="action-row-status" data-status="running" aria-hidden="true"></span>' +
    '<p data-part="now" class="usage-card-footer" role="status" aria-live="polite"></p>' +
    '<button data-part="view" data-track="package-releases.open-run" type="button" class="button-surface">View</button></div>' +
    '<div data-part="state" class="empty-state" role="status" aria-live="polite" hidden></div>' +
    '<ul data-part="rows" class="card-list action-rows" aria-label="Releases on the second host"></ul>' +
    '<p data-part="foot" class="usage-card-footer" hidden></p>';
  // In line with the card's other headings and rows; set here, so the first load carries no rule for it.
  Object.assign(host.style, { marginInline: '0', paddingInline: '14px' });
  part('rows').style.marginInline = '-14px';
  part('foot').style.marginBottom = '14px';
  Object.assign(part('head').style, { display: 'flex', alignItems: 'center', marginTop: '4px' });
  part('title').style.margin = '0';
  Object.assign(part('now').style, { flex: '1', minWidth: '0', margin: '0' });
  part('publish').addEventListener('click', function () {
    const mend = mendable();
    if (publishing()) openRun();
    else if (mend.length) repair(mend);
    else publish(sendable(), []);
  });
  part('check').addEventListener('click', check);
  part('view').addEventListener('click', openRun);
  part('about').addEventListener('click', function () { openAbout(body, title()); });
  // A card already open shows what was just saved; one not loaded yet reads it on opening.
  document.addEventListener('launcher:release-settings', function () {
    if (!host.hidden) loadReleases(true);
  });
}
