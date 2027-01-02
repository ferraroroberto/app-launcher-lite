/* The Packages card's two release sheets: a publish run's steps, and the
 * explainer behind the info button beside the section's heading.
 *
 * The steps sheet is the Publish all sheet's markup (views/coding-dialogs.html)
 * with one group of steps per release. It only draws the server's run, so closing
 * it stops nothing and opening it again shows where the run is. Both are built on
 * their first opening, so the page carries no markup for them.
 */

import { chip } from '../widgets/glance.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { openDocumentAt, openSettingsAt } from '../tabs.js';
import { RELEASE_DOC, RELEASE_SCOPE } from '../shared/release-scope.js';
import {
  between, introWords, isRunning, itemReason, itemTime, itemWord, itemsOf, stepWord, totals,
} from './package-publish-steps.js';

// Set on the elements, so the first load carries no rule for a sheet few visits open.
const LOOK = {
  steps: { maxHeight: 'none' }, // the dialog scrolls, not the list
  release: { fontSize: 'var(--font-body)', fontWeight: '600' },
  step: { paddingLeft: 'var(--space-md)' },
  name: { display: 'flex', alignItems: 'center', gap: 'var(--space-sm)' },
  time: { color: 'var(--muted)', fontSize: 'var(--font-body-sm)', fontWeight: '400', fontVariantNumeric: 'tabular-nums' },
  dot: { flex: 'none', display: 'inline-grid', placeItems: 'center', width: 'var(--icon-inline)', margin: '0' },
  ring: { width: '8px', height: '8px', border: '1.5px solid var(--muted)', borderRadius: '50%' },
  links: { flexDirection: 'row' },
  link: { flex: '1', justifyContent: 'center' },
};

function styled(el, look) {
  Object.assign(el.style, look);
  return el;
}

function span(className, text) {
  const el = document.createElement('span');
  el.className = className;
  if (text) el.textContent = text;
  return el;
}

function timeSpan(text) {
  return styled(span('package-publish-time', text), LOOK.time);
}

// A line that carries a running time. Only a change of its words rebuilds it, and the time is
// hidden from a screen reader, so a live region never reads the seconds out.
export function drawTimed(host, line) {
  const words = line.words + '|' + (line.after || '') + '|' + !!line.time;
  if (host.dataset.words !== words) {
    host.dataset.words = words;
    const time = timeSpan('');
    time.setAttribute('aria-hidden', 'true');
    host.replaceChildren(line.words, time, line.after || '');
  }
  host.querySelector('.package-publish-time').textContent = line.time ? '\u00a0· ' + line.time : '';
}

// `rest` is constant markup: the close button, then the body.
function fillSheet(d, name, glyph, rest) {
  d.id = name;
  d.className = 'detail-dialog';
  d.setAttribute('aria-labelledby', name + 'Title');
  // security-exempt: constant markup and the app's own icon(); no outside value
  d.innerHTML = '<div class="detail-card"><div class="detail-header"><h2 id="' + name + 'Title" tabindex="-1" autofocus>' +
    icon(glyph) + ' <span data-part="title"></span></h2>' + rest + '</div>';
  document.body.appendChild(d);
}

function part(d, name) {
  return d.querySelector('[data-part="' + name + '"]');
}

// ------------------------------------------------------------- the steps

const STEPS = '<button data-track="package-publish.close" type="button" class="icon-button detail-close" aria-label="Close">' +
  icon('x') + '</button></div>' +
  '<p data-part="intro" class="dialog-section-hint" role="status" aria-live="polite"></p>' +
  '<ul data-part="totals" class="git-sync-body git-sync-summary" aria-label="Totals by result" hidden></ul>' +
  '<ul data-part="steps" class="git-sync-body team-mirror-all-list package-publish-steps" aria-label="Releases and their steps"></ul>' +
  '<div class="detail-actions"><button data-part="done" data-track="package-publish.done" type="button" ' +
  'class="button-primary detail-save-btn">Close</button></div>';

let sheet = null;

const ENDED = {
  done: { glyph: 'circle-check', color: 'var(--accent-text)' },
  failed: { glyph: 'circle-x', color: 'var(--danger-text)' },
};
// Drawn by action-row.css: the spinner, and the "?" of a step nobody could confirm.
const SHARED_MARKS = new Set(['running', 'unknown']);

// The mark before a step's name; its chip says the same in words.
function dot(state) {
  const mark = styled(span('package-publish-dot'), LOOK.dot);
  mark.setAttribute('aria-hidden', 'true');
  mark.dataset.step = state;
  const ended = ENDED[state];
  if (ended) {
    mark.innerHTML = icon(ended.glyph);
    mark.style.color = ended.color;
  } else if (SHARED_MARKS.has(state)) {
    mark.classList.add('action-row-status');
    mark.dataset.status = state;
  } else mark.append(styled(span(''), LOOK.ring));
  return mark;
}

function line(className, name, time, word, reason) {
  const li = document.createElement('li');
  li.className = className;
  li.append(name);
  if (time) li.append(timeSpan(time));
  li.append(chip(word[0], word[1]));
  if (reason) li.append(span('git-sync-reasons', reason));
  return li;
}

function stepLine(step, now) {
  const name = styled(span('git-sync-name'), LOOK.name);
  name.append(dot(step.state), step.label);
  const li = line('package-publish-step', name, between(step.started_at, step.finished_at, now), stepWord(step.state), step.reason);
  styled(li, LOOK.step).dataset.step = step.state;
  return li;
}

function releaseLines(run, item, now) {
  const time = isRunning(run) && run.current === item.id ? '' : itemTime(run, item, now);
  const head = line('package-publish-release', styled(span('git-sync-name', item.name), LOOK.release), time, itemWord(run, item), itemReason(run, item));
  head.dataset.id = item.id;
  return [head, ...item.steps.map(function (step) { return stepLine(step, now); })];
}

function totalLine(t) {
  const li = line('', span('git-sync-name', t.word.charAt(0).toUpperCase() + t.word.slice(1)), '',
    [String(t.names.length), t.tone], t.names.join(', '));
  li.dataset.summary = t.state;
  return li;
}

export function drawPublish(run, remote) {
  if (!sheet || !run) return;
  const now = Date.now();
  const running = isRunning(run);
  const repair = itemsOf(run).some(function (i) { return i.steps.some(function (s) { return s.key === 'delete'; }); });
  part(sheet, 'title').textContent = (repair ? 'Repair on ' : 'Publish to ') + remote;
  drawTimed(part(sheet, 'intro'), introWords(run, now));
  const sums = running ? [] : totals(run);
  part(sheet, 'totals').replaceChildren(...sums.map(totalLine));
  part(sheet, 'totals').hidden = !sums.length;
  part(sheet, 'steps').replaceChildren(...itemsOf(run).flatMap(function (item) { return releaseLines(run, item, now); }));
  const done = part(sheet, 'done');
  done.textContent = running ? 'Publishing…' : 'Close';
  done.disabled = running;
}

// `onClosed` runs when the sheet closes, by either button or Escape.
export function openPublish(run, remote, onClosed) {
  if (!sheet) {
    sheet = document.createElement('dialog');
    sheet.dataset.surface = 'code.package-publish';
    sheet.dataset.trackView = 'sheet.package-publish';
    fillSheet(sheet, 'packagePublishSheet', 'send-horizontal', STEPS);
    styled(part(sheet, 'steps'), LOOK.steps);
    sheet.querySelector('.detail-close').addEventListener('click', function () { sheet.close(); });
    part(sheet, 'done').addEventListener('click', function () { sheet.close(); });
    sheet.addEventListener('close', onClosed);
  }
  drawPublish(run, remote);
  if (!sheet.open) sheet.showModal();
}

export function publishOpen() {
  return !!(sheet && sheet.open);
}

// ---------------------------------------------------------- the explainer

const ABOUT = '<button data-track="package-releases.about-close" type="button" class="icon-button detail-close" aria-label="Close">' +
  icon('x') + '</button></div>' +
  '<p class="dialog-section-hint">Publish copies each release that is missing on the second git host: the tag first, then the ' +
  'files, each checked against its tag. An existing tag is never moved.</p>' +
  '<p data-part="scope" class="dialog-section-hint"></p><p data-part="detected" class="dialog-section-hint"></p>' +
  '<div class="detail-actions">' +
  '<button data-part="settings" data-track="package-releases.settings" type="button" class="button-surface">Change in Settings</button>' +
  '<button data-part="docs" data-track="package-releases.docs" type="button" class="button-surface">How it works</button></div>';

let about = null;

// The checkout and the remotes in use, said as detected where nobody typed them in.
function whichWords(body) {
  if (!body.configured) return 'Second git host: unknown' + (body.why ? ', ' + body.why : '') + '.';
  return (body.checkout_detected || body.second_detected ? 'Detected on this computer' : 'Set in Settings') + ': checkout ' +
    body.checkout + ', releases on ' + body.source + ' copied to ' + body.remote + '.';
}

export function openAbout(body, title) {
  if (!about) {
    about = document.createElement('dialog');
    about.dataset.surface = 'code.package-releases-about';
    about.dataset.trackView = 'sheet.package-releases-about';
    fillSheet(about, 'packageReleasesAbout', 'info', ABOUT);
    part(about, 'scope').textContent = RELEASE_SCOPE;
    styled(about.querySelector('.detail-actions'), LOOK.links);
    ['settings', 'docs'].forEach(function (name) { styled(part(about, name), LOOK.link); });
    about.querySelector('.detail-close').addEventListener('click', function () { about.close(); });
    part(about, 'settings').addEventListener('click', function () { about.close(); openSettingsAt('releaseCheckout'); });
    part(about, 'docs').addEventListener('click', function () { about.close(); openDocumentAt(RELEASE_DOC); });
  }
  part(about, 'title').textContent = title;
  part(about, 'detected').textContent = whichWords(body);
  about.showModal();
}
