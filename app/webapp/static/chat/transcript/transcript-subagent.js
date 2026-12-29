/* A sub-agent's launch line in the main conversation.
 *
 * The server leaves a sub-agent's own prompt, steps and replies out of the
 * Chat pane (src/session_view/reading/subagents.py) and marks the main
 * agent's `task` call that launched it with `launch` ({call_id, name}) and,
 * once the log has started it, `subagent_launch` (its id and status). That
 * call renders as one compact line, never folded into the step lines: the
 * sub-agent's name and, while it runs or after it failed, a status chip. In
 * the live chat the line is a button that opens the sub-agent's own view
 * (subagent-view.js, registered with setLaunchOpener, so this renderer
 * never imports it); in a snapshot, with no session, it is plain text.
 *
 * Every page and tail response carries the session's `subagents`;
 * syncLaunchLines repaints each line's chip from it, so a background
 * sub-agent's line turns done without a read of its own.
 */

import { icon } from '../../_vendored/shell/icons/icons.js';

// A normal state gets no chip: done is the line alone. The list and the open view share it.
export const STATUS_CHIP = {
  running: { text: 'Running', tone: 'accent' },
  failed: { text: 'Failed', tone: 'danger' },
};

let opener = null;

// subagents-sheet.js hands the view's open function in at wire time.
export function setLaunchOpener(fn) {
  opener = fn;
}

export function isLaunch(e) {
  return !!e && e.kind === 'tool_call' && !!e.launch && !e.sidechain;
}

function paintStatus(chip, status) {
  const spec = STATUS_CHIP[status];
  chip.hidden = !spec;
  if (!spec) return;
  chip.textContent = spec.text;
  chip.dataset.tone = spec.tone;
}

// One sub-agent's status, for its launch line: what the server knew when it
// built the entry, else running (its start is written after the call's).
function entryStatus(e) {
  return (e.subagent_launch && e.subagent_launch.status) || 'running';
}

export function renderLaunch(e, opts) {
  const li = document.createElement('li');
  li.className = 'tr-launch-item';
  li.dataset.callId = e.launch.call_id;
  const live = !!(opts.session && opener);
  const line = document.createElement(live ? 'button' : 'div');
  line.className = 'tr-step-line tr-launch';
  if (live) {
    line.type = 'button';
    line.dataset.track = 'chat.subagent-open';
    line.setAttribute('aria-label', 'Open sub-agent ' + e.launch.name);
    const session = opts.session;
    line.addEventListener('click', function () { opener(session, e.launch.call_id); });
  }
  line.insertAdjacentHTML('beforeend', icon('messages-square', 'tr-step-chevron'));
  const label = document.createElement('span');
  label.className = 'tr-step-label';
  const name = document.createElement('b');
  name.textContent = e.launch.name;
  label.append('Sub-agent ', name);
  const chip = document.createElement('span');
  chip.className = 'chip tr-launch-status';
  paintStatus(chip, entryStatus(e));
  line.append(label, chip);
  if (live) line.insertAdjacentHTML('beforeend', icon('chevron-right', 'tr-step-chevron'));
  li.appendChild(line);
  return li;
}

// Repaint every launch line under `root` from the session's sub-agent list.
export function syncLaunchLines(root, subagents) {
  if (!root || !Array.isArray(subagents) || !subagents.length) return;
  const byCall = new Map(subagents.map(function (a) { return [a.call_id, a]; }));
  root.querySelectorAll('.tr-launch-item').forEach(function (li) {
    const agent = byCall.get(li.dataset.callId);
    if (agent) paintStatus(li.querySelector('.tr-launch-status'), agent.status);
  });
}
