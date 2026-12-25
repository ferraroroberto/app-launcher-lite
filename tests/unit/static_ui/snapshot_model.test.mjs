// Pin for the session snapshot's pure half: what the file carries, its name,
// the Terminal view's text and the theme selector rewrite. The document itself
// is the browser test's (tests/e2e/chat/_snapshot.py).
// Invoked by tests/unit/static_ui/test_snapshot_model.py.

import assert from 'node:assert/strict';

const {
  conversationEntries, conversationSpan, terminalBlocks, snapshotFileName,
  splitSelectors, themeSelector, probeSelector, askStatus, NOT_ANSWERED, CUT_NOTE,
} = await import('../../../app/webapp/static/chat/snapshot/snapshot-model.js');

const ask = {
  message: 'Which one?',
  fields: [{ title: 'Choice', kind: 'single', options: ['Left', 'Right'] }],
};
const entries = [
  { kind: 'user', text: 'hello', timestamp: '2026-03-01T10:00:00Z' },
  { kind: 'thinking', text: 'secret reasoning' },
  { kind: 'tool_call', name: 'shell', summary: 'TOOLCALL', result: 'TOOLOUTPUT' },
  { kind: 'tool_result', tool_use_id: 'other', text: 'ORPHANOUTPUT' },
  { kind: 'system', text: 'SYSTEM' },
  { kind: 'assistant', text: 'sub-agent chatter', sidechain: true },
  { kind: 'file', file: { name: 'a.png' } },
  { kind: 'tool_call', ask, call_id: 'q1', result: null },
  { kind: 'tool_result', tool_use_id: 'q1', text: 'picked', ask_outcome: 'answered',
    ask_answers: [{ picked: [2], text: '' }] },
  { kind: 'assistant', text: 'long', truncated: true, timestamp: '2026-03-01T11:00:00Z' },
];

// Messages and questions only; a question picks its answer up from a result
// entry that is itself dropped.
const kept = conversationEntries(entries);
assert.deepEqual(kept.map((e) => e.kind), ['user', 'tool_call', 'assistant']);
assert.equal(kept[1].ask_outcome, 'answered');
assert.equal(askStatus(kept[1]), 'Answered');
assert.equal(entries[7].result, null, 'the loaded entry is not changed');

const blocks = terminalBlocks(kept);
assert.deepEqual(blocks.map((b) => b.who), ['user', 'agent', 'agent']);
assert.equal(blocks[0].text, 'hello');
assert.equal(blocks[1].text, 'Which one?\nChoice\n  1. Left\n  2. Right\nAnswer: Right');
assert.equal(blocks[2].text, 'long\n' + CUT_NOTE);
assert.doesNotMatch(JSON.stringify(blocks), /TOOL|ORPHAN|SYSTEM|secret|chatter/);

// An unanswered question says so rather than reading as answered.
const open = conversationEntries([{ kind: 'tool_call', ask, call_id: 'q2', result: null }]);
assert.equal(askStatus(open[0]), NOT_ANSWERED);
assert.ok(terminalBlocks(open)[0].text.endsWith(NOT_ANSWERED));

assert.deepEqual(conversationSpan(kept), {
  first: Date.parse('2026-03-01T10:00:00Z'), last: Date.parse('2026-03-01T11:00:00Z'),
});
assert.deepEqual(conversationSpan([{ kind: 'user' }]), { first: null, last: null });

// <repo>-<title>-<YYYYMMDD-HHMM>.html, local time, safe characters only.
const when = new Date(2026, 2, 5, 9, 7);
assert.equal(snapshotFileName('my repo', 'Fix: a/b\\c?*"<>| now.', when),
  'my-repo-Fix-a-b-c-now-20260305-0907.html');
assert.equal(snapshotFileName('', '///', when), 'session-20260305-0907.html');
assert.equal(snapshotFileName('r', 'Überarbeitung 会议', when), 'r-Überarbeitung-会议-20260305-0907.html');
assert.ok(snapshotFileName('r'.repeat(200), 't'.repeat(200), when).length <= 40 + 60 + 20);

assert.deepEqual(splitSelectors('a, b:is(c, d), [data-x=","]'), ['a', 'b:is(c, d)', '[data-x=","]']);

assert.deepEqual(themeSelector('[data-theme="dark"] .x'), { selector: ':root .x', scheme: 'dark' });
assert.deepEqual(themeSelector(':root[data-theme=light]'), { selector: ':root:root', scheme: 'light' });
assert.deepEqual(themeSelector(':root:not([data-theme="dark"]) .x'),
  { selector: ':root:root .x', scheme: 'light' });
assert.deepEqual(themeSelector('.tr-turn[open]'), { selector: '.tr-turn[open]', scheme: null });

assert.equal(probeSelector('.a:hover::before'), '.a');
assert.equal(probeSelector('.a:focus-visible > .b'), '.a > .b');
assert.equal(probeSelector('::selection'), '*');
assert.equal(probeSelector('.a > ::-webkit-details-marker'), '.a > *');

console.log('OK');
