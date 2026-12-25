// Unit pin for the chief sheet's picks toggle: it clears every shown pick or
// puts the recommendations back, and touches nothing else. Synthetic questions
// only. Plain Node against the real ES modules, browser globals stubbed first.
// Invoked by tests/unit/board/test_owner_checks.py.

import assert from 'node:assert/strict';
import '../../js/_browser_stubs.mjs';

const { composeAnswers, togglePicks } = await import('../../../app/webapp/static/board/board-answers.js');

const items = [
  { question: 'One?', ref: 'demo#1', options: [{ label: 'Yes', recommended: true }, { label: 'No' }] },
  { question: 'Days?', ref: 'demo#2', multi: true,
    options: [{ label: 'Mon', recommended: true }, { label: 'Tue' }, { label: 'Wed', recommended: true }] },
  { question: 'Two?', ref: 'demo#3', options: [{ label: 'Keep', recommended: true }, { label: 'Drop' }] },
  { question: 'Filtered out?', ref: 'demo#4', options: [{ label: 'Go', recommended: true }] },
];
const shown = [0, 1, 2];
const files = [{ name: 'a.png' }];
const drafts = [
  { picks: [0], other: '', files: [] },
  { picks: [0, 2], other: 'not Friday', files },
  { picks: [0], other: '', files: [] },
  { picks: [0], other: '', files: [] },
];
const picks = () => drafts.map((d) => d.picks);

// --- clear: every shown pick goes; text, files and a hidden question stay ---
togglePicks(items, drafts, shown);
assert.deepEqual(picks(), [[], [], [], [0]]);
assert.equal(drafts[1].other, 'not Friday');
assert.equal(drafts[1].files, files);

// --- one pick after a clear is the only choice sent ---
drafts[1].other = '';
drafts[1].files = [];
drafts[2].picks = [1];
assert.equal(
  composeAnswers(items, drafts, '', shown, [], ''),
  'Answers from the Board (1 of 3):\n3. [demo#3] Two? → Drop\nSkipped: 1, 2');

// --- any pick at all means clear, not restore ---
togglePicks(items, drafts, shown);
assert.deepEqual(picks(), [[], [], [], [0]]);

// --- with none set, the recommendations come back ---
togglePicks(items, drafts, shown);
assert.deepEqual(picks(), [[0], [0, 2], [0], [0]]);

// --- typed text is a single-select's answer; a multi-select keeps both ---
togglePicks(items, drafts, shown);
drafts[0].other = 'later';
drafts[1].other = 'not Friday';
togglePicks(items, drafts, shown);
assert.deepEqual(picks(), [[], [0, 2], [0], [0]]);
assert.equal(drafts[0].other, 'later');

console.log('OK answer picks');
