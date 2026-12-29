/* A session's Sub-agents sheet (⋮ → Sub-agents).
 *
 * Reads GET .../subagents, which answers from the launch records alone, and
 * lists every sub-agent the session launched, in launch order: its name, its
 * kind and mode, and a status chip while it runs or after it failed. A row
 * closes the sheet and opens that sub-agent in place of the main chat
 * (subagent-view.js), which is when its conversation is first read; a Chat
 * launch line opens the same view directly.
 *
 * The ⋮ item shows only once the chat has seen a sub-agent (knownSubagents,
 * session-transcript.js).
 */

import { els } from '../state.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { AuthRequiredError, sessionRoute } from '../api.js';
import { setAsyncState } from '../widgets/async-state.js';
import { setLaunchOpener } from '../chat/transcript/transcript-subagent.js';
import { agentMeta, readFailure, statusChip } from './subagent-parts.js';
import { openSubagentView } from './subagent-view.js';

// { session } while the sheet is open; its identity guards a slow read landing
// in a sheet the reader has already left.
let view = null;

// The Links sheet's row: the name over a meta line, the status chip at the end.
function agentRow(a) {
  const row = document.createElement('div');
  row.className = 'link-row';
  const open = document.createElement('button');
  open.type = 'button';
  open.className = 'link-open';
  open.dataset.track = 'subagents.open';
  const name = document.createElement('span');
  name.className = 'link-title';
  name.textContent = a.name;
  const meta = document.createElement('span');
  meta.className = 'link-meta';
  meta.textContent = agentMeta(a);
  open.append(name, meta);
  open.addEventListener('click', function () {
    const session = view.session;
    closeSheet();
    openSubagentView(session, a.id);
  });
  row.appendChild(open);
  const chip = statusChip(a.status);
  if (chip) row.appendChild(chip);
  return row;
}

async function showList() {
  const target = view;
  els.subagentsBody.replaceChildren();
  setAsyncState(els.subagentsState, 'loading', { message: 'Reading sub-agents…', glyph: 'hourglass' });
  let data = null;
  try {
    data = await terminalJsonApi(sessionRoute(target.session.session_id, '/subagents'));
  } catch (exc) {
    if (exc instanceof AuthRequiredError) return;
  }
  if (view !== target) return;
  if (!data) {
    setAsyncState(els.subagentsState, 'error', { message: 'Could not load sub-agents.', retry: showList });
  } else if (!data.available) {
    setAsyncState(els.subagentsState, 'empty', { message: readFailure(data.reason), glyph: 'messages-square' });
  } else if (!data.subagents.length) {
    setAsyncState(els.subagentsState, 'empty', { message: 'No sub-agents in this session', glyph: 'messages-square' });
  } else {
    setAsyncState(els.subagentsState, 'ready');
    data.subagents.forEach(function (a) { els.subagentsBody.appendChild(agentRow(a)); });
  }
}

// `s` is a session as the list knows it (its id, agent and folder are read).
export function openSubagents(s) {
  if (!els.subagentsSheet || !s) return;
  view = { session: s };
  if (!els.subagentsSheet.open) els.subagentsSheet.showModal();
  showList();
}

function closeSheet() {
  if (els.subagentsSheet.open) els.subagentsSheet.close();
}

export function wireSubagents() {
  if (!els.subagentsSheet) return;
  setLaunchOpener(openSubagentView);
  els.subagentsClose.addEventListener('click', closeSheet);
  els.subagentsDone.addEventListener('click', closeSheet);
  els.subagentsSheet.addEventListener('close', function () { view = null; });
}
