/* A session's Sub-agents sheet (⋮ → Sub-agents, or a Chat launch line).
 *
 * Two views in one modal sheet. The list reads GET .../subagents and shows
 * every sub-agent the session launched, in launch order: its name, its kind
 * and mode, and a status chip while it runs or after it failed. A row opens
 * that sub-agent's own conversation, read from GET .../subagents?agent=<id>:
 * the prompt the main agent handed it, its steps and its replies, drawn by the
 * Chat pane's own renderer (appendEntries) and read-only. Opened from a launch
 * line it starts on the conversation; opened from the list it keeps a way back.
 *
 * Every agent with a transcript reader; the ⋮ item shows only once the chat
 * has seen a sub-agent (knownSubagents, session-transcript.js).
 */

import { els } from '../state.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { AuthRequiredError, sessionRoute } from '../api.js';
import { setAsyncState } from '../widgets/async-state.js';
import { appendEntries } from '../chat/transcript/transcript-render.js';
import { STATUS_CHIP, setLaunchOpener } from '../chat/transcript/transcript-subagent.js';

// Why the server could not read, in the words the sheet shows.
const REASON = {
  no_transcript: 'This session has no transcript to read yet',
  session_not_found: 'This session is no longer running',
  session_host_unreachable: 'The session host is not answering',
  subagent_not_found: 'This sub-agent is not in the transcript yet',
  read_failed: 'Couldn’t read the transcript',
};

// { session, seq, fromList } while the sheet is open; `seq` guards a slow read
// landing in a view the reader has already left.
let view = null;

function statusChip(status) {
  const spec = STATUS_CHIP[status];
  if (!spec) return null;
  const chip = document.createElement('span');
  chip.className = 'chip';
  chip.dataset.tone = spec.tone;
  chip.textContent = spec.text;
  return chip;
}

function agentMeta(a) {
  return [a.agent, a.mode === 'background' ? 'background' : null, a.description]
    .filter(Boolean).join(' · ');
}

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
  open.addEventListener('click', function () { showAgent(a.id, true); });
  row.appendChild(open);
  const chip = statusChip(a.status);
  if (chip) row.appendChild(chip);
  return row;
}

function setTitle(text) {
  els.subagentsTitleText.textContent = text;
}

async function read(path) {
  try {
    return await terminalJsonApi(sessionRoute(view.session.session_id, path));
  } catch (exc) {
    if (exc instanceof AuthRequiredError) throw exc;
    return null;
  }
}

async function showList() {
  const target = view;
  const seq = ++target.seq;
  setTitle('Sub-agents');
  els.subagentsBack.hidden = true;
  els.subagentsBody.replaceChildren();
  setAsyncState(els.subagentsState, 'loading', { message: 'Reading sub-agents…', glyph: 'hourglass' });
  let data;
  try {
    data = await read('/subagents');
  } catch (exc) {
    return;
  }
  if (view !== target || target.seq !== seq) return;
  if (!data) {
    setAsyncState(els.subagentsState, 'error', { message: 'Could not load sub-agents.', retry: showList });
  } else if (!data.available) {
    setAsyncState(els.subagentsState, 'empty', { message: REASON[data.reason] || REASON.read_failed, glyph: 'messages-square' });
  } else if (!data.subagents.length) {
    setAsyncState(els.subagentsState, 'empty', { message: 'No sub-agents in this session', glyph: 'messages-square' });
  } else {
    setAsyncState(els.subagentsState, 'ready');
    data.subagents.forEach(function (a) { els.subagentsBody.appendChild(agentRow(a)); });
  }
}

function conversation(data) {
  const head = document.createElement('p');
  head.className = 'links-note';
  head.textContent = agentMeta(data.agent) + ' ';
  const chip = statusChip(data.agent.status);
  if (chip) head.appendChild(chip);
  const list = document.createElement('ol');
  list.className = 'transcript-list';
  list.setAttribute('aria-label', 'Sub-agent conversation');
  appendEntries(list, data.entries, {
    agent: String(view.session.agent || 'copilot').toLowerCase(), session: view.session,
    live: null, pending: false, edited: false, toolErrors: data.tool_errors || 'reported',
    sessionStart: function () { return null; },
  });
  const parts = [head, list];
  if (data.partial) {
    const note = document.createElement('p');
    note.className = 'links-note';
    note.textContent = 'Only the start of a very long sub-agent run is shown';
    parts.push(note);
  }
  return parts;
}

async function showAgent(key, fromList) {
  const target = view;
  const seq = ++target.seq;
  target.fromList = !!fromList;
  els.subagentsBack.hidden = !fromList;
  els.subagentsBody.replaceChildren();
  setAsyncState(els.subagentsState, 'loading', { message: 'Reading the sub-agent…', glyph: 'hourglass' });
  let data;
  try {
    data = await read('/subagents?agent=' + encodeURIComponent(key));
  } catch (exc) {
    return;
  }
  if (view !== target || target.seq !== seq) return;
  if (!data) {
    setAsyncState(els.subagentsState, 'error', {
      message: 'Could not load the sub-agent.', retry: function () { showAgent(key, fromList); },
    });
  } else if (!data.available) {
    setAsyncState(els.subagentsState, 'empty', { message: REASON[data.reason] || REASON.read_failed, glyph: 'messages-square' });
  } else {
    setTitle(data.agent.name);
    setAsyncState(els.subagentsState, 'ready');
    els.subagentsBody.append(...conversation(data));
  }
}

function open(s) {
  view = { session: s, seq: 0, fromList: false };
  if (!els.subagentsSheet.open) els.subagentsSheet.showModal();
}

// `s` is a session as the list knows it (its id, agent and folder are read).
export function openSubagents(s) {
  if (!els.subagentsSheet || !s) return;
  open(s);
  showList();
}

// One sub-agent's conversation, by its id or its launching call's id.
export function openSubagent(s, key) {
  if (!els.subagentsSheet || !s) return;
  open(s);
  showAgent(key, false);
}

function closeSheet() {
  if (els.subagentsSheet.open) els.subagentsSheet.close();
}

export function wireSubagents() {
  if (!els.subagentsSheet) return;
  setLaunchOpener(openSubagent);
  els.subagentsClose.addEventListener('click', closeSheet);
  els.subagentsDone.addEventListener('click', closeSheet);
  els.subagentsBack.addEventListener('click', function () { if (view) showList(); });
  // Esc, the back gesture and both buttons end here: a read still in flight
  // lands nowhere.
  els.subagentsSheet.addEventListener('close', function () {
    if (view) view.seq += 1;
    view = null;
  });
}
