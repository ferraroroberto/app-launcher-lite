/* A lane stopped on its plan: the Board row for a Copilot lane whose plan-mode
 * turn ended on the "Plan Ready for Review" dialog carries the plan's summary
 * with Approve, Refine and Open session (`card.summary.plan`, built by
 * src/board/card_summary.py from the event log).
 *
 * Approve and a refine's note are typed into the lane's terminal by the server
 * (POST .../plan-review), which re-checks that this exact plan is still waiting
 * and that the dialog is on the screen before it types; the row keeps offering
 * the taps until the log shows the plan answered, so a tap that did not land is
 * never reported as done. Refine opens a sheet because the Board re-renders on
 * every poll and would drop a note typed inline.
 */

import { apiFailToast, sessionRoute, toast } from '../api.js';
import { fetchBoard } from '../board.js';
import { state } from '../state.js';
import { el } from '../dom-utils.js';
import { openTerminal } from '../lazy-views.js';
import { terminalJsonApi } from '../webauthn.js';
import { icon } from '../_vendored/icons/icons.js';
import { overlaySession } from './overlay-session.js';

function byId(id) { return document.getElementById(id); }

function refresh() { fetchBoard().catch(function () {}); }

// The server's verdict as words: `confirmed` is the log showing the plan answered.
function answered(res, done) {
  if (res.confirmed) toast(done, 'good');
  else toast('Sent, but the plan is still waiting. Check the session.');
  refresh();
}

async function send(card, body) {
  return terminalJsonApi(sessionRoute(card.session_id, '/plan-review'), {
    method: 'POST',
    body: Object.assign({ call_id: card.summary.plan.id }, body),
  });
}

async function approve(card, btn) {
  btn.disabled = true;
  try {
    answered(await send(card, { action: 'approve' }), 'Plan approved.');
  } catch (exc) {
    apiFailToast('Could not approve the plan', exc);
  }
  btn.disabled = false;
}

let noteCard = null;
let wired = false;

async function sendNote(btn) {
  const note = byId('planReviewNote').value.trim();
  if (!note) { toast('Write what to change first'); return; }
  btn.disabled = true;
  try {
    const res = await send(noteCard, { action: 'refine', note: note });
    byId('planReviewDialog').close();
    answered(res, 'Note sent; the lane is revising its plan.');
  } catch (exc) {
    apiFailToast('Could not send the note', exc);
  }
  btn.disabled = false;
}

function wire() {
  const dialog = byId('planReviewDialog');
  byId('planReviewClose').addEventListener('click', function () { dialog.close(); });
  dialog.addEventListener('click', function (ev) { if (ev.target === dialog) dialog.close(); });
  byId('planReviewSend').addEventListener('click', function () { sendNote(byId('planReviewSend')); });
  wired = true;
}

function openRefineSheet(card) {
  const dialog = byId('planReviewDialog');
  if (!dialog) return;
  if (!wired) wire();
  // The same plan keeps its half-typed note across the poll's redraws.
  if (!noteCard || noteCard.summary.plan.id !== card.summary.plan.id) byId('planReviewNote').value = '';
  noteCard = card;
  byId('planReviewPlan').textContent = card.summary.plan.summary;
  if (!dialog.open) dialog.showModal();
}

function planButton(label, cls, onClick) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'board-plan-btn ' + cls;
  btn.textContent = label;
  btn.addEventListener('click', function () { onClick(btn); });
  return btn;
}

// The plan block for a row, `null` for a card that waits on no plan.
export function planBlock(card) {
  const plan = card.summary && card.summary.plan;
  if (!plan || !card.session_id) return null;
  const block = el('div', 'board-plan');
  block.dataset.planId = plan.id;
  const head = el('div', 'board-plan-head');
  head.innerHTML = icon('clipboard-list');
  head.appendChild(el('span', '', 'Plan ready for review'));
  block.appendChild(head);
  block.appendChild(el('q', 'board-plan-text', plan.summary));
  const actions = el('div', 'board-plan-actions');
  const yes = planButton('Approve', 'button-primary', function (btn) { approve(card, btn); });
  yes.dataset.track = 'board.plan-approve';
  const refine = planButton('Refine', 'button-tint', function () { openRefineSheet(card); });
  refine.dataset.track = 'board.plan-refine';
  const open = planButton('Open session', 'button-ghost board-plan-open', function () {
    state.boardExpanded = null;
    openTerminal(overlaySession(card));
  });
  open.dataset.track = 'board.plan-open';
  actions.append(yes, refine, open);
  block.appendChild(actions);
  return block;
}

// A session row with its plan block, which wraps onto its own line under the row.
export function withPlan(li, card) {
  const block = planBlock(card);
  if (block) {
    li.classList.add('has-plan');
    li.appendChild(block);
  }
  return li;
}
