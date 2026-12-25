/* Session snapshot, the part with no DOM: which entries the file carries, its
 * name, the Terminal view's text and the selector rewrite that lets the saved
 * stylesheet follow the reader's light or dark setting. It imports nothing, so
 * plain Node pins it (tests/unit/static_ui/snapshot_model.test.mjs).
 */

function isMessage(e) {
  return (e.kind === 'user' || e.kind === 'assistant') && !e.sidechain;
}

function isAsk(e) {
  return e.kind === 'tool_call' && !!e.ask && !e.sidechain;
}

// The conversation and nothing else: what the user wrote, what the agent
// replied, and the questions it asked. A question's answer can sit on a
// separate result entry (call and result read on different pages), so it is
// folded onto the question here, before every result is dropped.
export function conversationEntries(entries) {
  const results = new Map();
  entries.forEach(function (e) {
    if (e.kind === 'tool_result' && e.tool_use_id) results.set(e.tool_use_id, e);
  });
  return entries.filter(function (e) { return isMessage(e) || isAsk(e); }).map(function (e) {
    if (!isAsk(e) || e.result != null) return e;
    const done = e.call_id ? results.get(e.call_id) : null;
    if (!done) return e;
    return Object.assign({}, e, {
      result: done.text, ask_outcome: done.ask_outcome, ask_answers: done.ask_answers,
    });
  });
}

export const NOT_ANSWERED = 'Not answered when this snapshot was taken';
const OUTCOME_LINES = {
  declined: 'Declined: the agent went on without an answer',
  cancelled: 'Cancelled: no answer was given',
  closed: 'Not answered: the question was dismissed',
};

export function askStatus(e) {
  if (e.result == null) return NOT_ANSWERED;
  const outcome = e.ask_outcome || 'closed';
  if (outcome === 'answered') return 'Answered';
  return OUTCOME_LINES[outcome] || OUTCOME_LINES.closed;
}

function askAnswer(field, answer) {
  const picked = (answer.picked || []).map(function (n) { return field.options[n - 1] || String(n); });
  if (answer.text) picked.push(answer.text);
  return picked.join(', ');
}

function askText(e) {
  const lines = [];
  if (e.ask.message) lines.push(e.ask.message);
  const answers = e.ask_outcome === 'answered' ? e.ask_answers : null;
  e.ask.fields.forEach(function (f, i) {
    lines.push(f.title);
    f.options.forEach(function (label, n) { lines.push('  ' + (n + 1) + '. ' + label); });
    const answer = answers && answers[i];
    if (answer) lines.push('Answer: ' + askAnswer(f, answer));
  });
  if (!answers) lines.push(e.ask_outcome === 'answered' && e.result ? e.result : askStatus(e));
  return lines.join('\n');
}

// The Terminal view: the same messages as text, a prompt behind the prompt
// mark `>` and everything from the agent behind `*`.
export const CUT_NOTE = '(cut short: the full text could not be read)';

export function terminalBlocks(entries) {
  return entries.map(function (e) {
    if (isAsk(e)) return { who: 'agent', mark: '*', text: askText(e) };
    const text = e.truncated ? (e.text || '') + '\n' + CUT_NOTE : e.text || '';
    return e.kind === 'user'
      ? { who: 'user', mark: '>', text: text }
      : { who: 'agent', mark: '*', text: text };
  });
}

// The first and last message times as epoch ms, null when none carries one.
export function conversationSpan(entries) {
  const times = entries.map(function (e) { return Date.parse(e.timestamp); })
    .filter(function (t) { return !Number.isNaN(t); });
  if (!times.length) return { first: null, last: null };
  return {
    first: times.reduce(function (a, b) { return Math.min(a, b); }),
    last: times.reduce(function (a, b) { return Math.max(a, b); }),
  };
}

// Letters and digits of any script survive; everything a file system or a
// share sheet may refuse becomes a hyphen.
function slug(text, max) {
  const clean = String(text || '').replace(/[^\p{L}\p{M}\p{N}_]+/gu, '-').replace(/^-+|-+$/g, '');
  return Array.from(clean).slice(0, max).join('').replace(/-+$/, '');
}

// <repo>-<session-title>-<YYYYMMDD-HHMM>.html, in the viewer's own time.
export function snapshotFileName(repo, title, when) {
  const two = function (n) { return String(n).padStart(2, '0'); };
  const stamp = when.getFullYear() + two(when.getMonth() + 1) + two(when.getDate())
    + '-' + two(when.getHours()) + two(when.getMinutes());
  const parts = [slug(repo, 40), slug(title, 60)].filter(Boolean);
  if (!parts.length) parts.push('session');
  return parts.join('-') + '-' + stamp + '.html';
}

// A selector list cut at its top-level commas.
export function splitSelectors(list) {
  const parts = [];
  let depth = 0;
  let quote = '';
  let part = '';
  for (const ch of String(list)) {
    if (quote) {
      if (ch === quote) quote = '';
    } else if (ch === '"' || ch === "'") quote = ch;
    else if (ch === '(' || ch === '[') depth += 1;
    else if (ch === ')' || ch === ']') depth -= 1;
    else if (ch === ',' && !depth) {
      parts.push(part.trim());
      part = '';
      continue;
    }
    part += ch;
  }
  parts.push(part.trim());
  return parts.filter(Boolean);
}

// The app picks its theme with a script that stamps html[data-theme]. The saved
// file has no script, so a themed selector drops the attribute (`:root` keeps
// its specificity) and names the colour scheme its rule belongs under.
export function themeSelector(selector) {
  let scheme = null;
  const out = selector
    .replace(/:not\(\[data-theme=["']?(dark|light)["']?\]\)/g, function (_all, theme) {
      scheme = theme === 'dark' ? 'light' : 'dark';
      return ':root';
    })
    .replace(/\[data-theme=["']?(dark|light)["']?\]/g, function (_all, theme) {
      scheme = theme;
      return ':root';
    });
  return { selector: out, scheme: scheme };
}

// A selector as querySelector can judge it: states and pseudo-elements, which
// no static document is in, come off.
export function probeSelector(selector) {
  const bare = selector
    .replace(/::[\w-]+(\([^()]*\))?/g, '')
    .replace(/:(hover|focus-visible|focus-within|focus|active|visited|before|after)(?![\w-])/g, '')
    .trim();
  if (!bare) return '*';
  return /[>+~]$/.test(bare) ? bare + ' *' : bare;
}
