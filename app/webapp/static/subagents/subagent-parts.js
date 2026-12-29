/* What the Sub-agents list and an open sub-agent both draw: the status chip,
 * the kind line and the words for a read the server refused. */

import { STATUS_CHIP } from '../chat/transcript/transcript-subagent.js';
import { el } from '../widgets/dom-utils.js';

const REASON = {
  no_transcript: 'This session has no transcript to read yet',
  session_not_found: 'This session is no longer running',
  session_host_unreachable: 'The session host is not answering',
  subagent_not_found: 'This sub-agent is not in the transcript yet',
  read_failed: 'Couldn’t read the transcript',
};

export function readFailure(reason) {
  return REASON[reason] || REASON.read_failed;
}

export function statusChip(status) {
  const spec = STATUS_CHIP[status];
  if (!spec) return null;
  const chip = el('span', 'chip', spec.text);
  chip.dataset.tone = spec.tone;
  return chip;
}

export function agentMeta(a) {
  return [a.agent, a.mode === 'background' ? 'background' : null, a.description]
    .filter(Boolean).join(' · ');
}
