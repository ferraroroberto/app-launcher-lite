/* Remove question: drop one of the chief's questions from its plan with no
 * chief turn. A swipe on the Board's question row (chief-plan.js) and the
 * button on each block of the answer sheet (board-answers.js) both land here.
 *
 * POST /api/board/questions/{id}/dismiss carries the plan version the Board
 * showed, so a question the chief has asked again since is never removed by a
 * tap on its old copy. The Copilot folder's writer does the edit, journals it
 * `dismissed` and keeps the chief from asking it again; nothing is typed to
 * the chief. Undo in the toast puts the question back (…/restore). Each reply
 * carries the plan as it is now, so the Board redraws from it at once.
 */

import { state } from '../state.js';
import { apiFailToast, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { usage } from '../shell/usage.js';
import { renderBoard } from './board.js';

// Only a question with the chief's own id can be named to the writer; an
// older plan row without one is answered as before.
export function canDismiss(item) {
  return !!(item && typeof item.id === 'string' && item.id);
}

function questionPath(id, verb) {
  return '/api/board/questions/' + encodeURIComponent(id) + '/' + verb;
}

// The sheet's own toast while its dialog is open, else the page's: a sheet
// that closed with its last question would hide the Undo.
function toastHost(o) {
  return o.host && o.host.closest('dialog[open]') ? o.host : undefined;
}

function adopt(plan) {
  if (plan && plan.state) state.chiefPlan = plan;
  renderBoard();
}

let busy = false;

// `opts.version` is the plan version the question was shown on (default: the
// Board's); `opts.host` is the open sheet's toast; `opts.onRemoved` / `opts.onRestored`
// let the sheet hide and show its block. Resolves true when it was removed.
export async function dismissQuestion(item, opts) {
  const o = opts || {};
  const plan = state.chiefPlan;
  if (busy || !canDismiss(item) || !plan || plan.state !== 'ok') return false;
  busy = true;
  let res;
  try {
    res = await terminalJsonApi(questionPath(item.id, 'dismiss'), {
      method: 'POST', body: { updated_at: o.version || plan.updated_at || '' },
    });
  } catch (exc) {
    apiFailToast('Question not removed', exc, { host: toastHost(o) });
    return false;
  } finally {
    busy = false;
  }
  if (o.onRemoved) o.onRemoved();
  adopt(res.plan);
  toast('Question removed', '', {
    icon: 'trash-2',
    host: toastHost(o),
    action: { label: 'Undo', onClick: function () { return restoreQuestion(item.id, o); } },
  });
  return true;
}

async function restoreQuestion(id, o) {
  let res;
  try {
    res = await terminalJsonApi(questionPath(id, 'restore'), { method: 'POST' });
  } catch (exc) {
    apiFailToast('Question not restored', exc, { host: toastHost(o) });
    return;
  }
  usage.track('board.question-restored');
  if (o.onRestored) o.onRestored();
  adopt(res.plan);
}
