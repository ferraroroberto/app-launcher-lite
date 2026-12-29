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
 * every poll and would drop a note typed inline. Its box is the shared composer
 * as a field (mic and paperclip, as Anything else on the answer sheet), mounted
 * per open so an upload or a take of a closed sheet never lands in the next one.
 */

import { apiFailToast, sessionRoute, toast } from '../../api.js';
import { fetchBoard } from '../board.js';
import { state } from '../../state.js';
import { el } from '../../widgets/dom-utils.js';
import { openTerminal, withComposer } from '../../shell/lazy-views.js';
import { terminalJsonApi } from '../../shell/webauthn.js';
import { icon } from '../../_vendored/shell/icons/icons.js';
import { overlaySession } from '../overlay-session.js';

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

// The longest note the route takes (src/transcript_flavors/ask_user_question.py
// FREE_TEXT_MAX); not imported from answer-item.js, which loads after first paint.
const NOTE_MAX = 20000;

let noteCard = null;
// The open sheet's box, and its text while the sheet is closed.
let noteBox = null;
let noteText = '';
let wired = false;

async function sendNote(btn) {
  const box = noteBox;
  if (!box) return;
  if (box.isBusy()) { toast('Still transcribing: wait for the transcript, then send'); return; }
  if (box.isUploading()) { toast('Still uploading: wait for the file, then send'); return; }
  const note = box.textarea.value.trim();
  if (!note) { toast('Write what to change first'); return; }
  if (note.length > NOTE_MAX) {
    toast('The note is ' + (note.length - NOTE_MAX) + ' characters over the ' + NOTE_MAX + ' limit: shorten it', 'error');
    return;
  }
  btn.disabled = true;
  try {
    const res = await send(noteCard, { action: 'refine', note: note });
    // Sent: the next open starts empty, whether or not the sheet closed meanwhile.
    box.textarea.value = '';
    noteText = '';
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
  dialog.addEventListener('close', function () {
    if (noteBox) {
      noteText = noteBox.textarea.value;
      noteBox.reset();
    }
    noteBox = null;
    byId('planReviewNote').replaceChildren();
  });
  byId('planReviewSend').addEventListener('click', function () { sendNote(byId('planReviewSend')); });
  wired = true;
}

function mountNote(card) {
  const host = el('div', '');
  byId('planReviewNote').replaceChildren(host);
  withComposer(function (kit) {
    if (!host.isConnected || !byId('planReviewDialog').open) return;
    noteBox = kit.mountComposer(host, {
      field: true,
      upload: function (file, signal, kind) { return kit.uploadSessionFile(card.session_id, file, signal, kind); },
    });
    noteBox.setPlaceholder('What should the plan change?');
    noteBox.textarea.value = noteText;
  });
}

function openRefineSheet(card) {
  const dialog = byId('planReviewDialog');
  if (!dialog) return;
  if (!wired) wire();
  // The same plan keeps its half-typed note across the poll's redraws.
  if (!noteCard || noteCard.summary.plan.id !== card.summary.plan.id) noteText = '';
  noteCard = card;
  byId('planReviewPlan').textContent = card.summary.plan.summary;
  if (!dialog.open) dialog.showModal();
  mountNote(card);
}

function planButton(label, cls, onClick) {
  const btn = el('button', 'board-plan-btn ' + cls, label);
  btn.type = 'button';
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
  block.appendChild(el('div', 'board-plan-text', plan.summary));
  const actions = el('div', 'board-plan-actions');
  const yes = planButton('Approve', 'button-tint', function (btn) { approve(card, btn); });
  yes.dataset.track = 'board.plan-approve';
  yes.dataset.rowAction = 'decision';
  const refine = planButton('Refine', 'button-ghost', function () { openRefineSheet(card); });
  refine.dataset.track = 'board.plan-refine';
  refine.dataset.rowAction = 'decision';
  const open = planButton('Open session', 'button-ghost board-plan-open', function () {
    state.boardExpanded = null;
    openTerminal(overlaySession(card));
  });
  open.dataset.track = 'board.plan-open';
  actions.append(yes, refine, open);
  block.appendChild(actions);
  return block;
}
