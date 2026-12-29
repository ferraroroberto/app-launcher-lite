/* A lane stopped at a tool-permission prompt: the Board row for a Copilot lane
 * whose turn is held open by Copilot's permission dialog carries what it asks
 * with Allow, Deny and Open session (`card.summary.permission`, built by
 * src/board/card_summary.py from the event log).
 *
 * Allow and Deny are typed into the lane's terminal by the server
 * (POST .../permission), which re-checks that this exact request is still the
 * only one waiting and that its dialog is on the screen before it types. Allow
 * is a plain "Yes" for this one call: "don't ask again" is never chosen from a
 * tap. The row keeps offering the taps until the log shows the request closed,
 * so a tap that did not land is never reported as done.
 */

import { apiFailToast, sessionRoute, toast } from '../../api.js';
import { fetchBoard } from '../board.js';
import { state } from '../../state.js';
import { el } from '../../widgets/dom-utils.js';
import { openTerminal } from '../../shell/lazy-views.js';
import { terminalJsonApi } from '../../shell/webauthn.js';
import { icon } from '../../_vendored/shell/icons/icons.js';
import { overlaySession } from '../overlay-session.js';

function refresh() { fetchBoard().catch(function () {}); }

async function answer(card, action, done, btn) {
  btn.disabled = true;
  try {
    const res = await terminalJsonApi(sessionRoute(card.session_id, '/permission'), {
      method: 'POST',
      body: { action: action, request_id: card.summary.permission.id },
    });
    if (res.confirmed) toast(done, 'good');
    else toast('Sent, but the request is still waiting. Check the session.');
    refresh();
  } catch (exc) {
    apiFailToast('Could not answer the request', exc);
  }
  btn.disabled = false;
}

function permissionButton(label, cls, onClick) {
  const btn = el('button', 'board-plan-btn ' + cls, label);
  btn.type = 'button';
  btn.addEventListener('click', function () { onClick(btn); });
  return btn;
}

// The permission block for a row, `null` for a card that waits on no permission prompt.
export function permissionBlock(card) {
  const ask = card.summary && card.summary.permission;
  if (!ask || !card.session_id) return null;
  const block = el('div', 'board-plan board-permission');
  block.dataset.permissionId = ask.id;
  const head = el('div', 'board-plan-head');
  head.innerHTML = icon('lock');
  head.appendChild(el('span', '', 'Waiting for permission'));
  block.appendChild(head);
  block.appendChild(el('div', 'board-plan-text', ask.what));
  const actions = el('div', 'board-plan-actions');
  const yes = permissionButton('Allow', 'button-tint', function (btn) {
    answer(card, 'allow', 'Allowed once.', btn);
  });
  yes.dataset.track = 'board.permission-allow';
  yes.dataset.rowAction = 'decision';
  const no = permissionButton('Deny', 'button-ghost', function (btn) {
    answer(card, 'deny', 'Denied.', btn);
  });
  no.dataset.track = 'board.permission-deny';
  no.dataset.rowAction = 'decision';
  const open = permissionButton('Open session', 'button-ghost board-plan-open', function () {
    state.boardExpanded = null;
    openTerminal(overlaySession(card));
  });
  open.dataset.track = 'board.permission-open';
  actions.append(yes, no, open);
  block.appendChild(actions);
  return block;
}
