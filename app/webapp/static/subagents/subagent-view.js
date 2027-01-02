/* One sub-agent, opened in place of the main chat: a nested agent.
 *
 * It covers the session overlay with the overlay's own look: a bar (back to the
 * main agent, the sub-agent's name, its model, its context use and credits, a
 * ⋮ menu) over its conversation, drawn by the Chat pane's renderer. Read-only:
 * a sub-agent takes no input and has no terminal, so neither shows. The main
 * chat stays laid out underneath, only invisible, so going back finds its
 * scroll position, open cards and draft as they were.
 *
 * Loading: nothing is read until a sub-agent is opened, then one
 * GET .../subagents?agent=<id>. While it is open the chat's own live read
 * carries it along (`agent`, `agent_after`, `agent_rev` on /transcript, added
 * by addSubagentCursor) and answers with what the sub-agent wrote since, if
 * anything. No request and no timer of its own, and going back drops the
 * parameters. What settled is appended and never touched again; only the
 * steps still running are redrawn.
 *
 * A figure the log does not carry is not drawn: no empty ring, no zero.
 */

import { els, state } from '../state.js';
import { AuthRequiredError, sessionRoute } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { isWideLayout } from '../shell/layout.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { mountScrollerPill, scrollerIsAway } from '../composer/latest-pill.js';
import { openRepoDiff, openSessionChanges } from '../changes/changes-overlay.js';
import { openLinks } from '../links/links-sheet.js';
import { downloadSnapshot } from '../chat/snapshot/snapshot-export.js';
import { harvestOpen, knownSubagents, restoreOpen } from '../chat/session-transcript.js';
import { fmtElapsed } from '../chat/transcript/transcript-steps.js';
import {
  appendEntries, isAgentTurn, openLinksOnThePc, syncTurnHead,
} from '../chat/transcript/transcript-render.js';
import { drawArc } from '../sessions/context-ring.js';
import { setSessionMode } from '../sessions/session-overlay.js';
import { sessionFullscreenOn, toggleSessionFullscreen } from '../terminal/session-fullscreen.js';
import { setAsyncState } from '../widgets/async-state.js';
import { el } from '../widgets/dom-utils.js';
import { agentMeta, readFailure, statusChip } from './subagent-parts.js';
import { openSubagents } from './subagents-sheet.js';

// The view's elements, built on the first open and kept.
let dom = null;
// null when closed, else the sub-agent on show: { session, key, agent, tail,
// rev, entries, settled, pendingNodes, toolErrors, stepsHidden, fromMode, opener }.
let nested = null;

const menu = createRowMenu({
  className: 'terminal-menu',
  placement: {
    against: function (kebab) { return kebab.closest('.terminal-bar'); },
    offset: 1, inset: 8,
  },
});

function barButton(glyph, label) {
  const btn = el('button', 'icon-button term-btn');
  btn.type = 'button';
  btn.title = label;
  btn.setAttribute('aria-label', label);
  btn.innerHTML = icon(glyph);
  return btn;
}

// --- the ⋮ menu: the session menu's entries that apply to a sub-agent. The
// rest (Rename, Compact, Interrupt, Quit session) act on the main agent.

function loaded() {
  return !!nested && !!nested.agent;
}

function scope() {
  return { id: nested.agent.id, name: nested.agent.name };
}

function menuItems() {
  const unread = function () { return !loaded(); };
  return [
    {
      dataset: { item: 'subagent-snapshot-btn', track: 'subagents.snapshot' },
      glyph: 'download', label: 'Download snapshot', hidden: unread,
      onTap: function () {
        downloadSnapshot(nested.session, {
          name: nested.agent.name, model: nested.agent.model || '', entries: nested.entries,
        });
      },
    },
    {
      dataset: { item: 'subagent-changed-files-btn', track: 'subagents.changed-files' },
      glyph: 'file-diff', label: 'Changed files', hidden: unread,
      onTap: function () { openSessionChanges(nested.session, nested.agent.name, { subagent: nested.agent.id }); },
    },
    {
      dataset: { item: 'subagent-repo-diff-btn', track: 'subagents.repo-diff' },
      glyph: 'git-branch', label: 'Show repo diff',
      hidden: function () { return !loaded() || !nested.session.project_dir; },
      onTap: function () { openRepoDiff(nested.session, nested.agent.name); },
    },
    {
      dataset: { item: 'subagent-links-btn', track: 'subagents.links' },
      glyph: 'link', label: 'Links', ariaLabel: 'Show links', hidden: unread,
      onTap: function () { openLinks(nested.session, scope()); },
    },
    {
      dataset: { item: 'subagent-list-btn', track: 'subagents.list' },
      glyph: 'messages-square', label: 'Sub-agents', ariaLabel: 'Show sub-agents',
      hidden: function () { return !nested || !knownSubagents(nested.session.session_id); },
      onTap: function () { openSubagents(nested.session); },
    },
    {
      dataset: { item: 'subagent-hide-steps-btn', track: 'subagents.hide-steps' },
      glyph: function () { return nested && nested.stepsHidden ? 'eye' : 'eye-off'; },
      label: function () { return nested && nested.stepsHidden ? 'Show steps' : 'Hide steps'; },
      hidden: unread,
      onTap: function () {
        nested.stepsHidden = !nested.stepsHidden;
        dom.list.classList.toggle('tr-hide-groups', nested.stepsHidden);
      },
    },
    {
      dataset: { item: 'subagent-fullscreen-btn', track: 'subagents.fullscreen' },
      glyph: 'maximize',
      label: function () { return sessionFullscreenOn() ? 'Exit full screen' : 'Full screen'; },
      hidden: isWideLayout,
      onTap: toggleSessionFullscreen,
    },
  ];
}

// --- the bar and the header line ---

function build() {
  const root = el('section', 'subagent-view');
  root.dataset.surface = 'terminal.subagent-view';
  root.setAttribute('aria-label', 'Sub-agent');
  const bar = el('div', 'terminal-bar');
  const back = barButton('chevron-left', 'Back to the main agent');
  back.dataset.track = 'subagents.back';
  back.addEventListener('click', leave);
  const title = el('span', 'terminal-title');
  const mark = el('span', 'terminal-title-icon');
  mark.innerHTML = icon('messages-square');
  const name = el('span', 'terminal-title-text');
  title.append(mark, name);
  const model = el('span', 'terminal-model');
  model.appendChild(el('span', 'terminal-model-label'));
  const ring = el('span', 'context-ring');
  ring.setAttribute('role', 'img');
  ring.append(els.contextRing.querySelector('svg').cloneNode(true), el('span', 'context-ring-label'));
  const kebab = barButton('ellipsis-vertical', 'Sub-agent actions');
  kebab.dataset.track = 'subagents.menu';
  const actions = el('div', 'terminal-bar-actions');
  actions.append(model, ring, kebab);
  bar.append(back, title, actions);

  const frame = el('div', 'latest-frame');
  const body = el('div', 'transcript-body');
  const head = el('div', 'subagent-head');
  const status = el('div', 'empty');
  status.setAttribute('role', 'status');
  const list = el('ol', 'transcript-list');
  list.setAttribute('aria-label', 'Sub-agent conversation');
  const note = el('p', 'subagent-head', 'Only the start of a very long sub-agent run is shown');
  body.append(head, status, list, note);
  const latest = el('button', 'latest-pill');
  latest.type = 'button';
  latest.dataset.track = 'subagents.latest';
  latest.setAttribute('aria-label', 'Jump to the latest message');
  latest.innerHTML = icon('arrow-down') + ' Latest';
  latest.hidden = true;
  frame.append(body, latest);
  root.append(bar, frame);

  dom = { root, back, name, model, ring, body, head, status, list, note };
  mountScrollerPill(latest, body);
  openLinksOnThePc(list);
  const menuEl = menu.attach('subagent', kebab, menuItems());
  if (menuEl) menuEl.dataset.surface = 'terminal.subagent-menu';
}

// Rounded to nothing is still something: a small run reads "<1%", not 0.
function percentText(percent) {
  return percent < 1 ? '<1%' : percent + '%';
}

function creditsText(credits) {
  return (credits < 0.01 ? '<0.01' : credits.toFixed(2)) + ' AIC';
}

// The run's figures, only those its log carries.
function factsLine(a) {
  const parts = [];
  if (a.effort) parts.push(a.effort + ' effort');
  if (a.tool_calls) parts.push(a.tool_calls + (a.tool_calls === 1 ? ' tool call' : ' tool calls'));
  if (a.tokens) parts.push(a.tokens.toLocaleString('en-GB') + ' tokens');
  if (a.duration_ms) parts.push('ran ' + fmtElapsed(a.duration_ms));
  if (a.ai_credits && a.context_percent == null) parts.push(creditsText(a.ai_credits));
  return parts.join(' · ');
}

function paintAgent(a) {
  dom.name.textContent = a ? a.name : 'Sub-agent';
  dom.name.parentElement.title = dom.name.textContent;
  dom.model.hidden = !(a && a.model);
  dom.model.firstElementChild.textContent = (a && a.model) || '';
  dom.model.title = a && a.model ? 'Model: ' + a.model : '';
  dom.ring.hidden = !a || a.context_percent == null;
  if (!dom.ring.hidden) {
    const shown = [percentText(a.context_percent)].concat(a.ai_credits ? creditsText(a.ai_credits) : []);
    drawArc(dom.ring, a.context_percent);
    dom.ring.lastElementChild.textContent = shown.join(' · ');
    dom.ring.title = 'Context window ' + shown.join(' used · ');
    dom.ring.setAttribute('aria-label', dom.ring.title);
  }
  dom.head.replaceChildren();
  dom.head.hidden = !a;
  if (!a) return;
  dom.head.append(el('span', '', agentMeta(a)));
  const chip = statusChip(a.status);
  if (chip) dom.head.append(chip);
  const facts = factsLine(a);
  if (facts) dom.head.append(el('span', 'subagent-facts', facts));
}

// --- the conversation ---

function draw(entries, pending) {
  const session = nested.session;
  return appendEntries(dom.list, entries, {
    agent: String(session.agent || 'copilot').toLowerCase(), session: session,
    live: null, pending: pending, edited: false, toolErrors: nested.toolErrors,
    sessionStart: function () { return null; },
  });
}

// Drop the steps drawn while still running, handing back what was open in them.
function clearPending() {
  const open = harvestOpen(nested.pendingNodes);
  nested.pendingNodes.forEach(function (node) {
    const host = isAgentTurn(node) ? null : node.closest('.tr-agent-item');
    node.remove();
    if (host) syncTurnHead(host, null);
  });
  nested.pendingNodes = [];
  return open;
}

// One read's answer: everything from `nested.tail` on.
function apply(part) {
  const stick = !!nested.agent && !scrollerIsAway(dom.body);
  const open = clearPending();
  const settled = part.entries.filter(function (e) { return e.offset < part.tail; });
  const running = part.entries.slice(settled.length);
  if (settled.length) draw(settled, false);
  nested.pendingNodes = running.length ? draw(running, true) : [];
  restoreOpen(dom.list, open);
  nested.settled = nested.settled.concat(settled);
  nested.entries = nested.settled.concat(running);
  nested.agent = part.agent;
  nested.tail = part.tail;
  nested.rev = part.rev;
  dom.note.hidden = !part.partial;
  paintAgent(part.agent);
  if (stick) dom.body.scrollTop = dom.body.scrollHeight;
}

async function load(target) {
  dom.list.replaceChildren();
  dom.list.classList.remove('tr-hide-groups');
  dom.note.hidden = true;
  paintAgent(null);
  setAsyncState(dom.status, 'loading', { message: 'Reading the sub-agent…', glyph: 'hourglass' });
  let data = null;
  try {
    data = await terminalJsonApi(sessionRoute(
      target.session.session_id, '/subagents?agent=' + encodeURIComponent(target.key)));
  } catch (exc) {
    if (exc instanceof AuthRequiredError) return;
  }
  if (nested !== target) return;
  if (!data) {
    setAsyncState(dom.status, 'error', {
      message: 'Could not load the sub-agent.', retry: function () { if (nested === target) load(target); },
    });
  } else if (!data.available) {
    setAsyncState(dom.status, 'empty', { message: readFailure(data.reason), glyph: 'messages-square' });
  } else {
    setAsyncState(dom.status, 'ready');
    target.toolErrors = data.tool_errors || 'reported';
    apply(data);
  }
}

// --- the chat's live read carries the open sub-agent (session-transcript.js) ---

export function addSubagentCursor(query) {
  if (!loaded()) return;
  query.set('agent', nested.agent.id);
  query.set('agent_after', String(nested.tail));
  query.set('agent_rev', String(nested.rev));
}

// An answer asked for before the reader moved to another sub-agent, or from a
// cursor since passed, does not apply.
export function takeSubagentTail(body) {
  const part = body.subagent;
  if (!part || !loaded()) return;
  if (part.agent.id === nested.agent.id && part.after === nested.tail) apply(part);
}

// --- open and close ---

// `key` is the sub-agent's id or its launching call's id; `s` the session.
export function openSubagentView(s, key) {
  if (!els.terminalOverlay || !state.sessionView || !s) return;
  if (!dom) build();
  const before = nested;
  nested = {
    session: s, key: key, agent: null, tail: 0, rev: null, entries: [], settled: [],
    pendingNodes: [], toolErrors: 'reported', stepsHidden: false,
    fromMode: before ? before.fromMode : state.sessionView.mode,
    opener: before ? before.opener : document.activeElement,
  };
  // The live read runs in Chat only; going back restores the pane it came from.
  if (state.sessionView.mode !== 'chat') setSessionMode('chat');
  els.terminalOverlay.appendChild(dom.root);
  els.terminalOverlay.dataset.nested = '1';
  dom.back.focus({ preventScroll: true });
  load(nested);
}

// Put the main agent back without choosing a pane: the overlay is closing or
// showing another session.
export function closeSubagentView() {
  if (!nested) return;
  nested = null;
  menu.close();
  dom.root.remove();
  dom.list.replaceChildren();
  delete els.terminalOverlay.dataset.nested;
}

function leave() {
  if (!nested) return;
  const { fromMode, opener } = nested;
  closeSubagentView();
  if (state.sessionView && state.sessionView.mode !== fromMode) setSessionMode(fromMode);
  if (opener && opener.isConnected) opener.focus({ preventScroll: true });
}
