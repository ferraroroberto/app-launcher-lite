/* The session overlay bar's model chip: names the session's model and, for a
 * Copilot session, opens the Switch model sheet. A pick goes to
 * POST /api/claude-code/sessions/<sid>/model, which refuses what it can at
 * once and otherwise accepts the switch as a job and replies. In the
 * background the server types Copilot's own /model <id> for that session only
 * (the default in Settings stays) and waits for Copilot's event log to report
 * the new model.
 *
 * The job rides on the session's row (`model_switch`), which the open view
 * already re-reads, so the chip follows it and a reload shows the same state.
 * The chip changes model only on that report, never optimistically: a switch
 * the server could not confirm leaves the old model showing and says why. The
 * chip is hidden whenever the session's model isn't known, never a guess.
 */

import { els, state } from '../state.js';
import { apiFailToast, sessionRoute, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { bindLongPressHint } from '../widgets/long-press-hint.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { startPoll } from '../_vendored/data/poll/poll.js';

// What a switch does, shown on the sheet (Copilot's own wording, probed live).
const SWITCH_NOTE = 'Copilot switches for this session only; the default model in Settings stays as it is.';

// How often the chip re-reads the session's row while a switch is under way.
const FOLLOW_MS = 2000;
// A row read before the server stored the job can still arrive after the
// reply: that long, a missing job is not yet a finished one.
const GRACE_MS = 4000;

// A switch this page asked for that the server has not taken (or refused):
// { sid, phase: 'switching' | 'unconfirmed', target, reason }.
let pending = null;
// The accepted switch this page follows to its end, so it can say how it
// ended: { sid, key, target, at, seen, announced }.
let watch = null;
let followPoll = null;
// Whether the last paint showed a switch under way: what keeps the follow poll
// armed. A flag rather than a read of the open view, because the chip paints
// while the view opens, before the view exists.
let following = false;
let refreshRow = null;

// The open view's way to re-read its session's row now (session-overlay.js).
export function setModelSwitchRefresh(fn) {
  refreshRow = fn;
}

// The open view's session, which its own row read keeps current (agent, kind,
// model, model_switch).
function viewSession() {
  return state.sessionView ? state.sessionView.session : null;
}

// Why this session's chip can't switch, or null when it can.
export function modelSwitchReason(s) {
  const agent = String((s && s.agent) || '').toLowerCase();
  if (agent !== 'copilot') return "This agent can't switch model inside a session";
  if (s.kind === 'remote') return 'Detached session: switch the model with /model in the PC console';
  return null;
}

// The job states the server has not settled yet.
const UNDER_WAY = { received: true, running: true };

function jobUnderWay(session) {
  const job = session && session.model_switch;
  return !!job && UNDER_WAY[job.state] === true;
}

function followSwitch() {
  following = true;
  if (!followPoll) {
    followPoll = startPoll(function () {
      if (refreshRow) refreshRow();
    }, FOLLOW_MS, { activeWhile: function () { return following; } });
  }
  followPoll.kick();
}

// What the chip shows for `session` now: { phase, target, reason } or null.
// The server's job is the truth once it is on the row; this page's own
// request covers the gap before it, and says how a switch it followed ended.
function currentSwitch(session, model) {
  const sid = session && session.session_id;
  if (pending && pending.sid === sid) {
    if (pending.phase !== 'unconfirmed' || model !== pending.target) return pending;
    pending = null; // Copilot reported it after all
  }
  const job = session && session.model_switch;
  if (watch && watch.sid !== sid) watch = null;
  if (job) return jobSwitch(session, job, model);
  if (!watch) return null;
  if (model === watch.target) {
    toast('Switched to ' + model, '', { icon: 'circle-check' });
    watch = null;
  } else if (!watch.seen && Date.now() - watch.at < GRACE_MS) {
    return { phase: 'switching', target: watch.target, reason: '' };
  } else {
    watch = null;
  }
  return null;
}

function jobSwitch(session, job, model) {
  if (!watch || watch.key !== job.key) {
    watch = { sid: session.session_id, key: job.key, target: job.label, at: Date.now(),
      seen: true, announced: !jobUnderWay(session) };
  }
  watch.seen = true;
  if (jobUnderWay(session)) {
    followSwitch();
    return { phase: 'switching', target: job.label, reason: '' };
  }
  if (model === job.label) return null; // Copilot reported it after all
  const reason = job.reason || job.detail || 'Copilot did not report it';
  if (!watch.announced) {
    watch.announced = true;
    toast('Switch to ' + job.label + ' not confirmed: ' + reason, 'error');
  }
  return { phase: 'unconfirmed', target: job.label, reason: reason };
}

function chipTitle(model, mine, reason) {
  if (mine && mine.phase === 'switching') return 'Switching to ' + mine.target + '…';
  if (mine) return 'Switch to ' + mine.target + ' not confirmed: ' + mine.reason;
  if (reason) return 'Model: ' + model + '. ' + reason;
  return 'Model: ' + model + '. Tap to switch';
}

// Paint the chip for `session`: its model, and whether a tap can switch it.
export function renderModelChip(session) {
  const chip = els.terminalModel;
  if (!chip) return;
  const model = String((session && session.model) || '').trim();
  const mine = currentSwitch(session, model);
  following = (!!mine && mine.phase === 'switching') || (!!watch && !watch.seen);
  (els.terminalModelLabel || chip).textContent = model;
  chip.hidden = !model;
  if (mine) chip.dataset.switch = mine.phase;
  else delete chip.dataset.switch;
  chip.setAttribute('aria-busy', String(!!mine && mine.phase === 'switching'));
  if (!model) {
    chip.removeAttribute('title');
    chip.removeAttribute('aria-label');
    return;
  }
  const reason = modelSwitchReason(session);
  if (reason) chip.setAttribute('aria-disabled', 'true');
  else chip.removeAttribute('aria-disabled');
  chip.title = chipTitle(model, mine, reason);
  chip.setAttribute('aria-label', chip.title);
}

// The models on the install's Copilot list, plus the one the session runs
// when the list no longer carries it, so the current row is always there.
function modelChoices(own) {
  const listed = ((state.config && state.config.copilot && state.config.copilot.models_available) || [])
    .map(String);
  return own && listed.indexOf(own) < 0 ? [own].concat(listed) : listed;
}

function pickRow(id, current, onPick) {
  const btn = document.createElement('button');
  btn.dataset.track = 'session.model-pick';
  btn.type = 'button';
  btn.className = 'settings-row model-switch-pick';
  btn.setAttribute('role', 'listitem');
  btn.dataset.value = id;
  const label = document.createElement('span');
  label.className = 'settings-row-label';
  label.textContent = id;
  btn.appendChild(label);
  if (id === current) {
    btn.setAttribute('aria-current', 'true');
    btn.setAttribute('aria-label', id + ', current model');
    const mark = document.createElement('span');
    mark.className = 'model-switch-current';
    mark.innerHTML = icon('circle-check');
    btn.appendChild(mark);
  }
  btn.addEventListener('click', function () { onPick(id); });
  return btn;
}

function openModelPicker(s) {
  const sheet = els.modelSwitchSheet;
  if (!sheet) return;
  const own = String(s.model || '');
  els.modelSwitchSheetNote.textContent = SWITCH_NOTE;
  els.modelSwitchList.replaceChildren.apply(
    els.modelSwitchList,
    modelChoices(own).map(function (id) {
      return pickRow(id, own, function (picked) {
        sheet.close();
        if (picked !== own) switchModel(s, picked);
      });
    }),
  );
  if (!sheet.open) sheet.showModal();
}

function repaintIfShowing(sid) {
  const s = viewSession();
  if (s && s.session_id === sid) renderModelChip(s);
}

async function switchModel(s, target) {
  const sid = s.session_id;
  pending = { sid: sid, phase: 'switching', target: target, reason: '' };
  watch = null;
  repaintIfShowing(sid);
  toast('Switching to ' + target + '…');
  let res;
  try {
    res = await terminalJsonApi(sessionRoute(sid, '/model'), {
      method: 'POST',
      body: { model: target, key: crypto.randomUUID() },
    });
  } catch (exc) {
    pending = { sid: sid, phase: 'unconfirmed', target: target,
      reason: (exc && exc.message) || 'the switch failed' };
    repaintIfShowing(sid);
    apiFailToast('Switch to ' + target + ' failed', exc);
    return;
  }
  // Accepted: the server types the switch now. The row's job takes over from
  // here; until a read shows it, the reply's own copy keeps the chip switching.
  pending = null;
  const job = res.job;
  s.model_switch = job;
  watch = { sid: sid, key: job.key, target: job.label, at: Date.now(), seen: false, announced: false };
  repaintIfShowing(sid);
  followSwitch();
}

export function wireModelChip() {
  const chip = els.terminalModel;
  if (!chip) return;
  bindLongPressHint(chip);
  chip.addEventListener('click', function () {
    const s = viewSession();
    if (!s) return;
    const reason = modelSwitchReason(s);
    if (reason) {
      toast(reason, '', { icon: 'info' });
      return;
    }
    if (pending && pending.sid === s.session_id && pending.phase === 'switching') {
      toast('Switching to ' + pending.target + '…');
      return;
    }
    if (jobUnderWay(s)) {
      toast('Switching to ' + s.model_switch.label + '…');
      return;
    }
    openModelPicker(s);
  });
  [els.modelSwitchSheetClose, els.modelSwitchSheetDone].forEach(function (b) {
    if (b) b.addEventListener('click', function () { els.modelSwitchSheet.close(); });
  });
  if (els.modelSwitchSheet) {
    els.modelSwitchSheet.addEventListener('click', function (ev) {
      if (ev.target === els.modelSwitchSheet) els.modelSwitchSheet.close();
    });
  }
}
