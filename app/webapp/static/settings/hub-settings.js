/* Settings › Local hub: the address of the local hub.
 *
 * Blank means the server finds the hub on this PC; the sheet then names the
 * address found and says it is detected, not saved, or why none was found.
 * The server checks the address answers /healthz before it saves anything, so a
 * refusal arrives as the reason in words and the saved value stays as it was.
 * Empty is a valid save: it goes back to finding the hub. The field follows the config
 * (renderHub, run on every config read); the status line below it shows the
 * last attempt only, so a stale "Saved" never outlives the next edit.
 */

import { state } from '../state.js';
import { jsonApi } from '../api.js';
import { fetchConfig } from './claude-options.js';

const byId = function (id) { return document.getElementById(id); };

// Which address is in use, and whether it was saved or detected.
function renderFound(cfg) {
  const line = byId('hubFound');
  const hub = cfg && cfg.llm_hub;
  if (!line) return;
  line.hidden = !hub;
  if (!hub) return;
  if (hub.source === 'saved') line.textContent = 'Saved address. Clear the field to detect the hub instead.';
  else if (hub.url) line.textContent = 'Hub found at ' + hub.url + ' (detected, not saved).';
  else line.textContent = 'Not confirmed: ' + hub.reason + '.';
}

// Puts the saved address in the field and returns what the Settings row shows:
// where the hub is. A loopback address reads as "This PC": the list
// speaks the user's words, the sheet's field keeps the URL. A field being typed
// in is left alone; a save passes `overFocus`, as its field is locked and
// nothing can be typed.
export function renderHub(cfg, overFocus) {
  const url = (cfg && cfg.llm_hub_url) || '';
  const field = byId('hubUrl');
  if (field && (overFocus || field !== document.activeElement)) field.value = url;
  renderFound(cfg);
  if (!url) {
    const found = cfg && cfg.llm_hub && cfg.llm_hub.url;
    return found ? 'Detected :' + new URL(found).port : 'Not found';
  }
  try {
    const at = new URL(url);
    return ['127.0.0.1', 'localhost', '[::1]'].includes(at.hostname) ? 'This PC' : at.host;
  } catch (_) { return url; }
}

function showResult(text, tone) {
  const out = byId('hubResult');
  out.textContent = text;
  out.className = tone === 'error' ? 'field-error' : 'field-help';
  out.hidden = !text;
}

// Saves `url` ('' clears it) and says how it went; a refusal is the server's own
// words (bad address, nothing listening, no answer) and leaves the saved value as
// it was. The controls stand down while the hub is being asked.
async function saveUrl(url) {
  const field = byId('hubUrl');
  const useLocal = byId('hubUseLocal');
  field.disabled = useLocal.disabled = true;
  showResult(url ? 'Checking the hub…' : '', 'ok');
  try {
    await jsonApi('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ llm_hub_url: url }),
    });
    await fetchConfig();
    showResult(url ? 'Saved. The hub answered at ' + url + '.' : 'Saved. No address is kept.', 'ok');
  } catch (exc) {
    showResult((exc && exc.message) || 'Not saved.', 'error');
  } finally {
    // Put the stored address back before unlocking: WebKit keeps focus on a
    // disabled field until the next frame, which a fast answer beats.
    renderHub(state.config, true);
    field.disabled = useLocal.disabled = false;
  }
}

export function wireHub() {
  const field = byId('hubUrl');
  // `change` fires on leaving the field or Enter, never per keystroke, so a
  // half-typed address is never sent to the hub.
  field.addEventListener('change', function () { saveUrl(field.value.trim()); });
  byId('hubUseLocal').addEventListener('click', function () {
    const local = (state.config && state.config.llm_hub_local) || {};
    // With nothing found there is nothing to save: an empty save would drop the
    // address already kept.
    if (!local.url) {
      showResult('Nothing saved: ' + (local.reason || 'no hub found') + '.', 'error');
      return;
    }
    field.value = local.url;
    saveUrl(local.url);
  });
}
