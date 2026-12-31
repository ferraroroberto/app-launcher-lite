/* A Done row's menu: Open merge request goes to GitLab (the row's own tap opens
 * the issue); Open proof report opens the merged UI MR's stored walkthrough,
 * while a "no proof" chip says the MR declared a UI diff shipped without one.
 * The server decides which (card.proof: 'available' | 'missing', card.proof_pr,
 * card.pr_url); a row with neither offers no report.
 * The report is fetched on tap, behind the passkey gate, and shown in the
 * sandboxed HTML viewer (no script, no network): it holds real-app screenshots
 * and never touches GitLab.
 */

import { api, apiFailToast, authHeaders } from '../api.js';
import { ensureTerminalToken } from '../shell/webauthn.js';
import { ACTION_ROW_MENU } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { chip } from '../widgets/glance.js';
import { offerReload } from '../shell/stale-chunk.js';
import { canSaveAsPlaybook, saveAsPlaybook } from './playbooks/playbooks.js';

// The row's meta-line chips: "no proof" when a UI PR shipped without a report,
// "Not planned" for an issue closed as not planned; none for any other state.
export function proofGapChips(card) {
  const chips = [];
  if (card.not_planned) chips.push(chip('Not planned', 'neutral', 'board-done-not-planned'));
  if (card.proof === 'missing') chips.push(chip('no proof', 'attention', 'board-proof-none'));
  return chips;
}

export async function openProof(card, btn) {
  btn.disabled = true;
  try {
    const tt = await ensureTerminalToken();
    const res = await api(
      '/api/board/proof/' + encodeURIComponent(card.repo) + '/' + encodeURIComponent(card.proof_pr),
      { headers: authHeaders({ terminalToken: tt }) },
    );
    if (!res.ok) {
      throw new Error(res.status === 404 ? 'no proof report is stored for that MR' : 'status ' + res.status);
    }
    // Named as the store names it; the viewer's Download saves it under that name.
    // The viewer's code loads with the first report opened, not with the lanes.
    const [text, viewer] = await Promise.all([res.text(), import('../widgets/lightbox.js').catch(offerReload)]);
    viewer.openTextPreview(card.repo + '-' + card.proof_pr + '.html', text, 'html', btn);
  } catch (exc) {
    apiFailToast('Could not open the proof report', exc);
  } finally {
    btn.disabled = false;
  }
}

// One menu for every Done row, today's and the earlier days'.
const doneMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

// Whether the row has anything to put behind a kebab.
export function hasDoneActions(card) {
  return !!card.pr_url || card.proof === 'available' || canSaveAsPlaybook(card);
}

export function attachDoneMenu(card, kebab) {
  kebab.doneCard = card;
  doneMenu.attach(card.repo + '#' + card.number, kebab, [
    {
      dataset: { item: 'board-done-pr', track: 'board.done-pr' }, glyph: 'git-pull-request',
      label: 'Open merge request', ariaLabel: 'Open MR !' + card.pr + ' on GitLab',
      hidden: !card.pr_url,
      onTap: function () { window.open(card.pr_url, '_blank', 'noopener'); },
    },
    {
      dataset: { item: 'board-done-proof', track: 'board.done-proof' }, glyph: 'file-text',
      label: 'Open proof report',
      ariaLabel: 'Open the proof report for ' + card.repo + ' MR !' + card.proof_pr,
      hidden: card.proof !== 'available',
      onTap: function () { openProof(card, kebab); },
    },
    {
      dataset: { item: 'board-done-playbook', track: 'board.done-playbook' }, glyph: 'save',
      label: 'Save as playbook…',
      ariaLabel: 'Save the brief of ' + card.repo + ' #' + card.number + ' as a playbook',
      hidden: !canSaveAsPlaybook(card),
      onTap: function () { saveAsPlaybook(card, kebab); },
    },
  ]).dataset.surface = 'board.done-menu';
}

// The earlier days' rows are kept across renders: attaching them again keeps
// an open menu open.
export function reattachDoneMenus(root) {
  root.querySelectorAll('.board-done-kebab').forEach(function (kebab) {
    attachDoneMenu(kebab.doneCard, kebab);
  });
}

// Called once every Done row of a render is built (row-menu endRender).
export function endDoneMenuRender() { doneMenu.endRender(); }
