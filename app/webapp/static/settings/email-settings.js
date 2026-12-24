/* Settings › Email: the switch that lets the chief read the Inbox through
 * folder-explorer, and its live state.
 *
 * The switch is a config field like every other; the state is not stored. It is read
 * from GET /api/email/status each time the sheet opens and after the switch changes,
 * and a read that fails is shown as such, never as Available.
 */

import { state } from '../state.js';
import { jsonApi } from '../api.js';
import { wireConfigSwitch } from './claude-options.js';
import { setSwitch } from '../_vendored/controls/switch/switch.js';

const byId = function (id) { return document.getElementById(id); };

// The server's `state`, in the owner's words.
const STATE_WORD = {
  available: 'Available',
  'not-answering': 'Folder Explorer not answering',
  'not-set-up': 'Email not set up there',
};

// What the Settings row shows: the switch, not a probe (the sheet has the live state).
export function emailValue(email) {
  return email && email.enabled ? 'On' : 'Off';
}

export function renderEmail(cfg) {
  const toggle = byId('emailToggle');
  if (toggle) setSwitch(toggle, !!(cfg && cfg.email && cfg.email.enabled));
}

function showState(line, status) {
  if (!status.enabled) {
    line.hidden = true;
    return;
  }
  const word = STATE_WORD[status.state] || 'Not confirmed';
  line.textContent = status.reason ? word + ': ' + status.reason : word;
  // The async vocabulary: only a confirmed Available is ready; every other answer is an error.
  line.dataset.state = status.state === 'available' ? 'ready' : 'error';
  line.hidden = false;
}

// Reads the live state into the sheet. Never throws: a failed read is a line saying so.
async function loadState() {
  const line = byId('emailState');
  if (!line) return;
  const enabled = !!(state.config && state.config.email && state.config.email.enabled);
  if (!enabled) {
    line.hidden = true;
    return;
  }
  try {
    showState(line, await jsonApi('/api/email/status'));
  } catch (_) {
    line.textContent = 'Not confirmed: the launcher did not answer.';
    line.dataset.state = 'error';
    line.hidden = false;
  }
}

export function wireEmail() {
  wireConfigSwitch(byId('emailToggle'), 'email_enabled', {
    label: 'Email',
    after: loadState,
  });
  // The state is read each time the sheet opens, however it was opened.
  const sheet = byId('emailSheet');
  if (sheet) {
    new MutationObserver(function () {
      if (sheet.open) loadState();
    }).observe(sheet, { attributes: true, attributeFilter: ['open'] });
  }
}
