/* Settings > Awake with lid closed.
 *
 * The state is GET /api/settings/lid-keep-awake (powercfg, read on every
 * Settings visit and never at boot: the subprocess costs more than the whole
 * config), so the switch never claims a position it cannot back: an
 * unreadable state paints as `mixed` with its reason, never as off, and a PC
 * with no lid hides the row. A tap changes the power plan and paints the
 * server's read-back; a refusal shows Windows' plain reason beside the switch
 * and the state is re-read, never an optimistic flip.
 */
import { els } from '../state.js';
import { apiFailToast, jsonApi, toast } from '../api.js';
import { setSwitch } from '../_vendored/controls/switch/switch.js';

const LID_URL = '/api/settings/lid-keep-awake';

// What the switch shows, and a count of reads and taps: a read overtaken by a
// later one, or by a tap, must not paint its older answer.
let lid = null;
let generation = 0;

function showStatus(text) {
  const status = els.lidKeepAwakeStatus;
  if (!status) return;
  status.textContent = text || '';
  status.hidden = !text;
}

function paint(next) {
  lid = next;
  const row = els.lidKeepAwakeRow;
  const btn = els.lidKeepAwakeToggle;
  if (!row || !btn) return;
  const visible = !!lid && lid.state !== 'unsupported';
  row.hidden = !visible;
  if (els.lidKeepAwakeHelp) els.lidKeepAwakeHelp.hidden = !visible;
  if (!visible) {
    showStatus('');
    return;
  }
  const known = lid.state === 'on' || lid.state === 'off';
  setSwitch(btn, lid.state === 'on');
  if (!known) {
    btn.setAttribute('aria-checked', 'mixed');
    btn.querySelector('.toggle-label').textContent = 'UNKNOWN';
    showStatus((lid.reason || 'The lid close setting could not be read.') + ' It is shown as unknown.');
  } else {
    showStatus('');
  }
}

export async function loadLidKeepAwake() {
  const mine = ++generation;
  let next;
  try {
    next = (await jsonApi(LID_URL)).lid_keep_awake;
  } catch (_exc) {
    next = { state: 'unknown', reason: null };
  }
  if (mine === generation) paint(next);
}

async function toggle() {
  const next = !(lid && lid.state === 'on');
  const mine = ++generation;
  try {
    const body = await jsonApi(LID_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: next }),
    });
    if (mine === generation) paint(body.lid_keep_awake);
    toast(next ? 'The PC stays awake with the lid closed.' : 'Closing the lid works as before.', 'good');
  } catch (exc) {
    const detail = exc && exc.body && exc.body.detail;
    await loadLidKeepAwake();
    showStatus(typeof detail === 'string' ? detail : 'The lid close setting could not be changed.');
    apiFailToast('Awake with lid closed failed', exc);
  }
}

export function wireLidKeepAwake() {
  if (els.lidKeepAwakeToggle) els.lidKeepAwakeToggle.addEventListener('click', toggle);
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') loadLidKeepAwake();
  });
}
