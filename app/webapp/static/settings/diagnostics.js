/* Settings > Diagnostics.
 *
 * Save diagnostics asks the PC to write the chosen window of every Lite log
 * to one redacted text file (POST /api/diagnostics) and shows where it
 * landed. Download fetches that file back (GET /api/diagnostics/<name>) and
 * hands it to the browser, so the phone can keep or send it. Both calls carry
 * the passkey terminal token: the file holds terminal-grade content.
 *
 * Under them, the last webapp restarts the tray had to force (GET
 * /api/heal-incidents), read each time the sheet opens, and the lane wake
 * trail (lane-trail.js), read with them and again when the window changes.
 */
import { els } from '../state.js';
import { apiFailToast, apiRaw, jsonApi } from '../api.js';
import { runBusy } from '../_vendored/controls/button/busy.js';
import { ensureTerminalToken, terminalJsonApi } from '../shell/webauthn.js';
import { saveAs } from '../shared/save-as.js';
import { loadLaneTrail } from './lane-trail.js';

let savedName = '';

function showResult(text) {
  if (!els.diagnosticsResult) return;
  els.diagnosticsResult.textContent = text || '';
  els.diagnosticsResult.hidden = !text;
}

function kilobytes(bytes) {
  return Math.max(1, Math.round((bytes || 0) / 1024)) + ' KB';
}

async function save() {
  const minutes = Number(els.diagnosticsWindow ? els.diagnosticsWindow.value : 60);
  const out = await runBusy(els.diagnosticsSave, async function () {
    showResult('Saving…');
    const body = await terminalJsonApi('/api/diagnostics', { method: 'POST', body: { minutes: minutes } });
    savedName = body.name;
    showResult('Saved ' + body.records + ' log records (' + kilobytes(body.bytes) + ') to ' + body.path);
    els.diagnosticsDownload.hidden = false;
  }, { done: 'Diagnostics saved.', fail: 'Save diagnostics failed' });
  if (!out.ok && !out.ignored) showResult('');
}

async function download() {
  if (!savedName) return;
  try {
    const res = await apiRaw('/api/diagnostics/' + encodeURIComponent(savedName), {
      terminalToken: await ensureTerminalToken(),
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    saveAs(savedName, await res.blob());
  } catch (exc) {
    apiFailToast('Download failed', exc);
  }
}

function line(text, muted) {
  const div = document.createElement('div');
  div.textContent = text;
  if (muted) div.className = 'muted';
  return div;
}

function incidentRow(incident) {
  const li = document.createElement('li');
  // The PC's own clock, as the saved file's lines are stamped.
  const at = incident.at.slice(0, 16).replace('T', ' ');
  li.append(line(incident.cause), line([at, incident.outcome].filter(Boolean).join(' · ')), line(incident.reason, true));
  return li;
}

// A failed read says so: an empty list would claim nothing ever happened.
async function loadIncidents(list) {
  let rows;
  try {
    const incidents = (await jsonApi('/api/heal-incidents')).incidents;
    rows = incidents.length ? incidents.map(incidentRow) : [line('None recorded.', true)];
  } catch (_) {
    rows = [line('Not known: the launcher did not answer.', true)];
  }
  list.replaceChildren(...rows.map(function (row) {
    if (row.tagName === 'LI') return row;
    const li = document.createElement('li');
    li.append(row);
    return li;
  }));
}

export function wireDiagnostics() {
  const sheet = document.getElementById('diagnosticsSheet');
  const list = document.getElementById('healIncidents');
  const trail = document.getElementById('laneTrail');
  if (sheet && list) {
    new MutationObserver(function () {
      if (!sheet.open) return;
      loadIncidents(list);
      loadLaneTrail(trail);
    }).observe(sheet, { attributes: true, attributeFilter: ['open'] });
    els.diagnosticsWindow.addEventListener('change', function () { loadLaneTrail(trail); });
  }
  if (els.diagnosticsSave) els.diagnosticsSave.addEventListener('click', save);
  if (els.diagnosticsDownload) els.diagnosticsDownload.addEventListener('click', download);
}
