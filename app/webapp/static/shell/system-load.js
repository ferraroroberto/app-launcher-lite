/* The page header's CPU reading: "is the box loaded?" at a glance
 * on every tab, and "by what?" one tap away.
 *
 * Every pane's home-head carries a .cpu-reading button left of the theme
 * toggle. The number is the usage, the hub's whole-machine figure, which the
 * Sessions card's CPU section draws from this same reading
 * (sessions/cpu-section.js); its colour is the computer's health: muted at
 * rest, attention or danger when the CPU has averaged high for minutes (the
 * server's rule, src/system_load.py) or the hub's verdict on the machine is
 * "watch" or "act" (cpu-level.js takes the worse of the two). A short spike
 * never colours it. With no reading from the hub the number is "–", never "0%"
 * and never the server's own sample, which supplies only the level, the memory
 * and the process rows.
 *
 * One small poll for the whole page, never one per tab: the server answers
 * from cached readings, and the poll skips while the
 * page is hidden. Coming back to the foreground reads once at once. While
 * the sampler is still taking its first sample, one short retry follows.
 *
 * The verdict is the server's cached answer (GET /api/system/health: its
 * sampler reads the hub, a request never does), asked for on every third load
 * poll while the page is visible. One that could not be read is "Not confirmed"
 * in the sheet with the reason, never "OK", and colours nothing. The same
 * verdict feeds the ports, commit, memory-user and disk rows
 * (health/machine-health.js) and the alerts, each with its Clear
 * (health/pc-alerts.js); a cleared one is out of the verdict until it recurs.
 *
 * The sheet also shows the PC's private IP with a Copy action. The address
 * comes from the /api/status payload the page already holds and is re-read
 * (POST /api/status/refresh) each time the sheet opens; one that could not be
 * read is "Unknown" and Copy is disabled.
 */

import {
  SYSTEM_HEALTH_POLL_MS, SYSTEM_LOAD_WARMING_MAX_RETRIES, SYSTEM_LOAD_WARMING_RETRY_MS, state,
} from '../state.js';
import { copyText, jsonApi, logPollFailure } from '../api.js';
import { el, sheetRow } from '../widgets/dom-utils.js';
import { pctText } from '../shared/format.js';
import { renderCpu } from '../sessions/cpu-section.js';
import { launcherAnswered, launcherFailed, wireLauncherLight } from '../health/launcher-light.js';
import { HEALTH_TONES, headerLevel } from './cpu-level.js';

// A webapp that hangs never fails a read by itself, and the poll waits for each
// one to settle. Under the poll's 10 s, so a hang shows within one interval.
const LOAD_TIMEOUT_MS = 8000;

// The last payload; null when the fetch itself failed. Before the first
// answer it reads as the server's own "still taking the first sample".
let reading = { level: 'unknown', reason: 'warming' };
// The hub's verdict: undefined before the first answer, null when the launcher
// could not be asked.
let health;
let healthAskedAt = -Infinity;
// The machine rows' drawing code, loaded when the sheet first opens: only a tap
// needs it, so the first load does not carry it.
let appendMachineRows = null;
let alertsBlock = null;
let retryTimer = null;
let warmingRetries = 0;

// The server's own sample: the level, memory and process rows.
function sampleKnown(r) {
  return !!(r && r.level !== 'unknown');
}

// The machine's CPU percent, from the hub; null when there is no reading.
function machinePercent(r) {
  return r && r.cpu && r.cpu.state === 'ok' ? r.cpu.percent : null;
}

// Why a reading is unknown, in words: each condition its own message.
function unknownText(r) {
  const reason = r ? r.reason : 'fetch';
  if (reason === 'warming') return 'Reading the CPU…';
  if (reason === 'stale') return 'Last reading is too old';
  if (reason === 'error') return "Couldn't read the CPU";
  return "Couldn't reach the launcher";
}

function gb(bytes) {
  return (bytes / 1024 ** 3).toFixed(1).replace(/\.0$/, '');
}

function coresText(n) {
  const v = Math.round(n * 10) / 10;
  return v + (v === 1 ? ' core' : ' cores');
}

// What the CPU's own level adds to the label: how long the average has held.
const CPU_WORDS = { attention: ', high for 2 minutes', danger: ', very high for 5 minutes' };

function renderReadings() {
  const percent = machinePercent(reading);
  const known = percent !== null;
  const h = healthView();
  // A number whose sample is still warming is shown, uncoloured.
  const level = headerLevel(known && sampleKnown(reading) ? reading.level : 'unknown', h.verdict);
  const text = known ? pctText(percent) : '–';
  const verdict = HEALTH_TONES[h.verdict] ? HEALTH_WORDS[h.verdict].toLowerCase() : '';
  let label = known ? 'CPU ' + text + (CPU_WORDS[reading.level] || '') : 'CPU load unknown';
  if (verdict) label += '. PC health: ' + verdict + (h.reason ? ', ' + h.reason : '');
  label += known && !verdict ? '. Show the busiest processes' : '. Show details';
  document.querySelectorAll('.cpu-reading').forEach(function (btn) {
    btn.textContent = text;
    btn.dataset.level = level;
    btn.title = verdict ? 'CPU load. PC health: ' + verdict : 'CPU load';
    btn.setAttribute('aria-label', label);
  });
}

// What the hub's verdict reads as here. Anything Lite could not read (no answer
// yet is `pending`) is its own state and never reads "OK".
const HEALTH_WORDS = { ok: 'OK', watch: 'Watch', act: 'Needs action', unknown: 'Not confirmed' };

function healthView() {
  if (health === undefined) return { verdict: 'pending' };
  if (!health || !HEALTH_WORDS[health.verdict]) return { verdict: 'unknown', why: 'launcher' };
  return health;
}

// Each condition its own message: the config, the hub, the read.
function unknownHealthText(h) {
  if (h.why === 'not_found') return 'No hub found on this PC: see Settings > Local hub';
  if (h.why === 'unreachable') return "Couldn't reach the hub";
  if (h.why === 'unreadable') return "The hub's answer wasn't a verdict";
  if (h.why === 'hub') return h.reason || "The hub couldn't confirm the machine's health";
  if (h.why === 'warming') return 'Reading the hub…';
  if (h.why === 'overrun') return 'The hub is taking too long to answer';
  if (h.why === 'stale') return 'Last hub reading is too old';
  if (h.why === 'error') return "Couldn't read the hub";
  return "Couldn't reach the launcher";
}

// The verdict first: a coloured header reading points here. Then what is
// flagged: a Clear per alert, or the hub's one line when it lists none. A cleared
// condition still over its limit is said in words, so it never reads "OK".
function appendHealthRows(body, h, alerts) {
  const over = h.still_over || [];
  const word = h.verdict === 'pending' ? 'Reading…'
    : h.verdict === 'ok' && over.length ? 'Cleared' : HEALTH_WORDS[h.verdict];
  const row = sheetRow('Health', word, 'health');
  if (HEALTH_TONES[h.verdict]) row.lastChild.dataset.tone = HEALTH_TONES[h.verdict];
  ipRowNode().after(row);
  if (alerts && !alerts.parentNode) row.after(alerts);
  const notes = h.verdict === 'unknown' ? [unknownHealthText(h)]
    : alerts ? [] : [h.reason, h.fix ? 'Suggested: ' + h.fix : null];
  if (over.length) notes.push('Cleared, still over the limit: ' + over.join('; '));
  notes.filter(Boolean).forEach(function (text) {
    body.appendChild(el('p', 'cpu-sheet-note', text));
  });
}

// The PC's private IP and a Copy that puts exactly that string on the
// clipboard. First in the sheet, so it shows whether or not the CPU read.
// One node for the page's life, updated in place: the sheet's other rows are
// rebuilt on every poll, and a button replaced between press and release
// never receives its click.
let ipRow = null;

function ipRowNode() {
  if (ipRow) return ipRow;
  ipRow = sheetRow('IP', 'Unknown', 'ip');
  const btn = el('button', 'button-ghost', 'Copy');
  btn.type = 'button';
  btn.dataset.track = 'cpu.copy-ip';
  btn.addEventListener('click', function () {
    const ip = state.status && state.status.private_ip;
    if (ip) copyText(ip, 'IP address', { host: document.getElementById('cpuSheetToast') });
  });
  ipRow.appendChild(btn);
  return ipRow;
}

function syncIpRow() {
  const row = ipRowNode();
  const ip = state.status && state.status.private_ip;
  // An address is the system's word, so it is drawn as code (COMP-11).
  row.querySelector('.usage-sheet-value').replaceChildren(ip ? el('code', null, ip) : 'Unknown');
  row.querySelector('button').disabled = !ip;
  return row;
}

// Keeps the IP row and the alerts attached and drops everything else.
function resetSheetBody(body, alerts) {
  const row = syncIpRow();
  if (row.parentNode !== body) {
    body.replaceChildren(row);
    return;
  }
  Array.from(body.children).forEach(function (n) {
    if (n !== row && n !== alerts) n.remove();
  });
}

// Re-read the address when the sheet opens, so a changed one shows without a
// reload. A failed read, or one that found nothing, keeps the last value.
async function refreshIp() {
  let body;
  try {
    body = await jsonApi('/api/status/refresh', { method: 'POST' });
  } catch (exc) {
    logPollFailure('private ip refresh failed', exc);
    return;
  }
  if (!body || !body.discovery_ok) return;
  state.status = Object.assign({}, state.status, { private_ip: body.private_ip });
  const dialog = sheet();
  if (dialog && dialog.open) renderSheet();
}

function renderSheet() {
  const body = document.getElementById('cpuSheetBody');
  if (!body) return;
  const h = healthView();
  const alerts = alertsBlock && alertsBlock(h, takeHealth);
  resetSheetBody(body, alerts);
  // The address stays first: it is read at a glance and shows whether or not
  // the rest could be read. The verdict and the machine rows follow, then the CPU.
  appendHealthRows(body, h, alerts);
  if (h.verdict !== 'unknown' && appendMachineRows) appendMachineRows(body, h);
  appendReadingRows(body);
}

// The sheet's CPU row: the hub's percent, or why there is none.
function cpuRowText(r) {
  const percent = machinePercent(r);
  if (percent !== null) return r.cores ? pctText(percent) + ' of ' + r.cores + ' cores' : pctText(percent);
  return r && r.cpu ? 'No reading from local-llm-hub' : unknownText(r);
}

function appendReadingRows(body) {
  const r = reading;
  const cpuRow = sheetRow('CPU', cpuRowText(r), 'cpu');
  if (machinePercent(r) !== null && sampleKnown(r) && r.level !== 'normal') cpuRow.lastChild.dataset.tone = r.level;
  body.appendChild(cpuRow);
  if (!sampleKnown(r)) {
    // No answer at all, or still the first one: the CPU row has said it.
    if (r && r.cpu) body.appendChild(sheetRow('Processes', unknownText(r), 'top-none'));
    return;
  }
  const mem = r.memory;
  body.appendChild(sheetRow(
    'Memory',
    mem && mem.total_bytes
      ? gb(mem.used_bytes) + ' of ' + gb(mem.total_bytes) + ' GB (' + pctText(mem.percent) + ')'
      : 'Unknown',
    'memory'
  ));
  body.appendChild(el('p', 'cpu-sheet-caption', 'Busiest processes, last few seconds'));
  if (!r.top || !r.top.length) {
    body.appendChild(sheetRow('Processes', 'None busy', 'top-none'));
    return;
  }
  r.top.forEach(function (p, i) {
    body.appendChild(sheetRow(groupLabel(p), coresText(p.cores), 'top-' + i));
  });
  // What the rows above do not explain, so they add up to the CPU line.
  // Hidden when it rounds to nothing.
  if (typeof r.other_cores === 'number' && Math.round(r.other_cores * 10) > 0) {
    body.appendChild(sheetRow('Everything else', coresText(r.other_cores), 'other'));
  }
}

// "python ×16 · fleet-config-wt-1440": a count only for a real group (never
// "×1"), and the repo or worktree folder when the server resolved one.
function groupLabel(p) {
  return p.name + (p.count > 1 ? ' ×' + p.count : '') + (p.owner ? ' · ' + p.owner : '');
}

function sheet() {
  return document.getElementById('cpuSheet');
}

function render() {
  renderReadings();
  const dialog = sheet();
  if (dialog && dialog.open) renderSheet();
}

// The server answers from its sampler's cache, so this never waits on the hub.
// A verdict still warming up is asked again on the next poll, not in 30 s.
async function fetchHealth() {
  const askedAt = healthAskedAt = Date.now();
  let answer = null;
  try {
    answer = await jsonApi('/api/system/health');
  } catch (exc) {
    logPollFailure('pc health poll failed', exc);
  }
  // A clear answered meanwhile: this one was read before it.
  if (healthAskedAt !== askedAt) return;
  health = answer;
  if (health && health.why === 'warming') healthAskedAt = -Infinity;
  render();
}

function takeHealth(answer) {
  health = answer;
  healthAskedAt = Date.now();
  render();
}

export async function fetchSystemLoad() {
  if (document.hidden) return;
  // Its own request: a slow answer must never hold up the CPU reading.
  if (Date.now() - healthAskedAt >= SYSTEM_HEALTH_POLL_MS) fetchHealth().catch(function () {});
  try {
    reading = await jsonApi('/api/system/load', { signal: AbortSignal.timeout(LOAD_TIMEOUT_MS) });
  } catch (exc) {
    reading = null;
    render();
    // An old figure would pass for the machine's load now.
    renderCpu(null);
    launcherFailed(exc);
    logPollFailure('system load poll failed', exc);
    return;
  }
  render();
  renderCpu(reading && reading.cpu);
  const launcher = reading && reading.launcher;
  launcherAnswered(launcher);
  // The samplers' first answers land ~2 s after the first read wakes them:
  // a short retry instead of a "–" for a whole poll, a bounded number of times.
  if (!reading || (reading.reason !== 'warming' && !(launcher && launcher.why === 'warming'))) {
    warmingRetries = 0;
  } else if (!retryTimer && warmingRetries < SYSTEM_LOAD_WARMING_MAX_RETRIES) {
    warmingRetries += 1;
    retryTimer = setTimeout(function () {
      retryTimer = null;
      fetchSystemLoad().catch(function () {});
    }, SYSTEM_LOAD_WARMING_RETRY_MS);
  }
}

function openSheet() {
  const dialog = sheet();
  if (!dialog) return;
  renderSheet();
  if (!dialog.open) dialog.showModal();
  refreshIp().catch(function () {});
  if (!appendMachineRows) loadMachineRows().catch(function () {});
}

// The sheet opens at once without the machine rows; they join when the module lands.
async function loadMachineRows() {
  try {
    ({ appendMachineRows, alertsBlock } = await import('../health/machine-health.js'));
  } catch (exc) {
    logPollFailure('machine rows failed to load', exc);
    return;
  }
  const dialog = sheet();
  if (dialog && dialog.open) renderSheet();
}

function closeSheet() {
  const dialog = sheet();
  if (dialog && dialog.open) dialog.close();
}

// The poll itself is armed by main.js after the boot fetch, like every
// other poll, and it owns the read on return to the foreground; this wires the taps.
export function wireSystemLoad() {
  renderReadings();
  wireLauncherLight();
  // Filled however it was opened, not only on the next poll.
  if (sheet()) new MutationObserver(render).observe(sheet(), { attributeFilter: ['open'] });
  document.querySelectorAll('.cpu-reading').forEach(function (btn) {
    btn.addEventListener('click', openSheet);
  });
  const close = document.getElementById('cpuSheetClose');
  const done = document.getElementById('cpuSheetDone');
  if (close) close.addEventListener('click', closeSheet);
  if (done) done.addEventListener('click', closeSheet);
}
