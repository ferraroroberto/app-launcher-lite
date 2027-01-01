/* Settings › Folders › Package releases: the second git host's checkout and its two
 * remotes, with glab's sign-in beside them.
 *
 * The server owns what can be offered (src/package_sync/release_setup.py). Built
 * here rather than in the sheet's markup, which is part of the first paint.
 */

import { apiFailToast, jsonApi, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { fillSelect } from './claude-options.js';
import { RELEASE_DOC, RELEASE_SCOPE } from '../shared/release-scope.js';

const GLAB = {
  'logged-in': 'logged in',
  'not-logged-in': 'not logged in',
  'not-installed': 'not logged in (glab is not installed)',
  unknown: 'unknown',
};
const GLYPH = '<svg class="icon settings-row-chevron" aria-hidden="true" focusable="false"><use href="#i-';

let setup = null;

function field(id) {
  return document.getElementById(id);
}

function row(label, control, glyph) {
  return '<div class="row-control-group" data-row-surface="settings"><label class="settings-row row-control">'
    + '<span class="settings-row-label">' + label + '</span>' + control + GLYPH + glyph + '"></use></svg></label></div>';
}

function select(id, track) {
  return '<select data-track="' + track + '" id="' + id + '" class="settings-row-select" aria-describedby="releaseHelp"></select>';
}

// What the app found by itself, or why it found nothing.
function foundWords() {
  const found = [setup.checkout_detected ? 'the checkout' : '', setup.second_detected ? 'the second remote' : ''].filter(Boolean);
  return (found.length ? 'Detected on this computer: ' + found.join(' and ') + '. Change either to save your own. ' : '')
    + (setup.why ? 'Unknown: ' + setup.why + '. ' : '');
}

function render() {
  const input = field('releaseCheckout');
  // The card's link lands on this field already focused, so only typed text is kept.
  if (input !== document.activeElement || !input.value) input.value = setup.checkout;
  const names = setup.remotes || [];
  // A saved name the checkout no longer has still shows as itself, marked.
  const options = function (current, detected) {
    const extra = current && names.indexOf(current) === -1
      ? [{ value: current, label: current + (setup.remotes ? ' (not a remote)' : '') }] : [];
    return names.map(function (n) { return { value: n, label: n === detected ? n + ' (detected)' : n }; }).concat(extra);
  };
  fillSelect(field('releaseSource'), options(setup.source), setup.source,
    function (v) { save({ release_source_remote: v }); });
  fillSelect(field('releaseSecond'),
    [{ value: '', label: 'Automatic' }].concat(options(setup.second, setup.second_detected ? setup.second : '')),
    setup.second, function (v) { save({ release_second_remote: v }); });
  field('releaseHelp').textContent = foundWords()
    + 'The checkout the fleet packages are released from, the remote its releases are made on, and the remote '
    + 'that gets a copy. Publish runs that checkout’s own script.';
  const glab = setup.glab;
  field('releaseGlab').textContent = 'glab' + (glab.host ? ' for ' + glab.host : '') + ': ' + (GLAB[glab.state] || GLAB.unknown);
}

// Read each time the Folders sheet opens and after a save.
export async function loadReleaseSetup() {
  if (!field('releaseCheckout')) return;
  field('releaseGlab').textContent = 'glab: checking…';
  try {
    setup = await jsonApi('/api/package-sync-releases/setup');
  } catch (exc) {
    field('releaseGlab').textContent = 'glab: unknown';
    field('releaseHelp').textContent = 'Could not read the release settings.';
    return;
  }
  render();
}

async function save(patch) {
  try {
    await terminalJsonApi('/api/config', { method: 'POST', body: patch });
    toast('Release settings saved.', 'good');
    // The Packages card reads its releases again on this.
    document.dispatchEvent(new CustomEvent('launcher:release-settings'));
  } catch (exc) {
    apiFailToast('Save failed', exc);
  }
  await loadReleaseSetup();
}

export function wireReleaseSettings() {
  const body = document.querySelector('#foldersSheet .settings-sheet-body');
  if (!body || field('releaseCheckout')) return;
  const group = document.createElement('div');
  group.innerHTML = '<h3 class="opt-group-title">Package releases</h3>'
    + '<p class="field-help">' + RELEASE_SCOPE + '</p>'
    + row('Release checkout', '<input data-track="folders.release-checkout" id="releaseCheckout" type="text" class="row-control-input" '
      + 'autocomplete="off" autocapitalize="off" spellcheck="false" aria-describedby="releaseHelp">', 'pencil')
    + row('Source remote', select('releaseSource', 'folders.release-source'), 'chevron-down')
    + row('Second remote', select('releaseSecond', 'folders.release-second'), 'chevron-down')
    + '<p id="releaseHelp" class="field-help"></p>'
    + '<p id="releaseGlab" class="field-help" role="status" aria-live="polite"></p>'
    + '<div class="card-toolbar"><button data-track="folders.release-docs" data-open-document="' + RELEASE_DOC
    + '" type="button" class="button-surface">How it works</button></div>';
  body.append(group);
  field('releaseCheckout').addEventListener('change', function () {
    save({ release_checkout: field('releaseCheckout').value.trim() });
  });
}
