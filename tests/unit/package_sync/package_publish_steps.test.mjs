// Unit pin for what a release publish says: package-publish-steps.js. Runs under
// plain Node; invoked by tests/unit/package_sync/test_package_publish_steps_js.py.

import assert from 'node:assert/strict';

const m = await import('../../../app/webapp/static/apps/package-publish-steps.js');

const at = (s) => new Date(Date.UTC(2026, 0, 1, 0, 0, s)).toISOString();
const now = Date.parse(at(24));
const step = (key, state, from, to, reason = '') => ({
  key, label: key, state, started_at: from == null ? null : at(from), finished_at: to == null ? null : at(to), reason,
});
const first = { id: 'a-v1', name: 'a 1', steps: [step('tag', 'done', 0, 3), step('upload', 'running', 9)] };
const second = { id: 'b-v2', name: 'b 2', steps: [step('tag', 'waiting'), step('upload', 'waiting')] };
const run = { started_at: at(0), finished_at: null, done: 0, current: 'a-v1', step: 'Build and upload', results: [], items: [first, second] };

assert.deepEqual([m.took(0), m.took(59), m.took(72)], ['0s', '59s', '1m 12s']);
assert.equal(m.between(null, null, now), '', 'a step that never began has no time');
assert.equal(m.countWords(run), '1 of 2');
assert.deepEqual(m.liveWords(run, now), { words: 'a 1\u00a0· build and upload', time: '24s' });
assert.equal(m.introWords(run, now).words, 'Publishing 1 of 2');
assert.deepEqual([m.itemWord(run, first)[0], m.itemWord(run, second)[0]], ['publishing…', 'waiting']);
assert.deepEqual(m.liveWords({ ...run, current: null, items: undefined }, now).words, 'Checking both hosts…');

// The end: a failed middle step says its own reason, so the release does not repeat it.
const failed = { ...second, steps: [step('tag', 'done', 31, 33), step('upload', 'failed', 38, 72, 'refused'), step('read-back', 'not-run')] };
const over = { ...run, finished_at: at(72), current: null, done: 2, items: [{ ...first, steps: [step('tag', 'done', 0, 31)] }, failed],
  results: [{ tag: 'a-v1', state: 'published', detail: '' }, { tag: 'b-v2', state: 'failed', detail: 'refused' }] };
assert.equal(m.introWords(over, now).words, 'Done: 2 releases run in 1m 12s, 1 failed.');
assert.deepEqual(m.totals(over).map((t) => [t.state, t.names]), [['published', ['a 1']], ['failed', ['b 2']]]);
assert.equal(m.itemReason(over, failed), '');
assert.equal(m.itemTime(over, failed, now), '41s', 'a step that did not run does not hide the time');
// A release no step was run for says why itself; a stopped run never leaves one reading as in flight.
const skipped = { ...over, results: [over.results[0], { tag: 'b-v2', state: 'skipped', detail: 'another commit' }] };
assert.equal(m.itemReason(skipped, second), 'another commit');
const stopped = { ...run, finished_at: at(5), error: 'the disk is full', current: null };
assert.equal(m.itemWord(stopped, second)[0], 'not run');
assert.equal(m.introWords(stopped, now).words, 'The publish stopped: the disk is full');
// A restart forgets the run: its end is unknown, never "already in sync".
assert.match(m.introWords({ started_at: null, finished_at: null, results: [] }, now).words, /unknown: the app restarted/);
// A state this page does not know reads unknown, never as good.
assert.equal(m.stepWord('odd')[0], 'unknown');
