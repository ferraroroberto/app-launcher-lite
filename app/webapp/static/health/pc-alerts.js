/* The PC load sheet's alerts: one row per thing the hub flags, each with a
 * Clear that takes it off this window until it happens again.
 *
 * The server keeps the clears (src/monitoring/pc_alerts.py) and answers with
 * the verdict that is left; the hub's own verdict does not change.
 *
 * The rows are one block kept for as long as the same alerts show, updated in
 * place: the sheet redraws on every poll, and a button replaced between press
 * and release never receives its click.
 */

import { apiFailToast, jsonApi } from '../api.js';
import { el } from '../dom-utils.js';

let block = null;

function clearButton(id, onCleared) {
  const btn = el('button', 'button-ghost', 'Clear');
  btn.type = 'button';
  btn.dataset.track = 'cpu.clear-alert';
  btn.addEventListener('click', async function () {
    btn.disabled = true;
    try {
      onCleared(await jsonApi('/api/system/health/clear', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: id }),
      }));
    } catch (exc) {
      apiFailToast('Could not clear the alert', exc, { host: document.getElementById('cpuSheetToast') });
    }
    btn.disabled = false;
  });
  return btn;
}

// The alerts' block, or null when nothing is flagged. `onCleared` gets the
// verdict that is left.
export function alertsBlock(health, onCleared) {
  const alerts = health.alerts || [];
  const key = alerts.map(function (a) { return a.id; }).join('\n');
  if (!key) return null;
  if (!block || block.dataset.alerts !== key) {
    block = el('div');
    block.dataset.alerts = key;
    alerts.forEach(function (a, i) {
      const row = el('div', 'row usage-sheet-row');
      row.dataset.row = 'alert-' + i;
      row.append(el('span'), clearButton(a.id, onCleared));
      block.appendChild(row);
    });
  }
  alerts.forEach(function (a, i) {
    const row = block.children[i];
    // The Health row above names the worst level; a milder alert says its own.
    const text = (a.level !== health.verdict && a.level === 'watch' ? 'Watch: ' : '') + a.reason;
    row.firstChild.textContent = text;
    row.lastChild.setAttribute('aria-label', 'Clear alert: ' + a.reason);
  });
  return block;
}
