// Unit pin for a linked Team mirrors row's state pill: team-mirror-state.js
// rowState. Every combination of state, counts, staleness, a running check and
// a failed one gives exactly one pill, in the first-match order the module
// names. Runs under plain Node; invoked by tests/unit/team_mirror/test_team_mirror_state_js.py.

import assert from 'node:assert/strict';

const { rowState } = await import('../../app/webapp/static/apps/team-mirror-state.js');

const TONES = new Set(['accent', 'attention', 'neutral', 'danger']);
let seen = 0;
for (const state of [undefined, 'unchecked', 'error', 'behind', 'up_to_date']) {
  for (const behind of [undefined, null, 0, 2]) {
    for (const teamChanges of [0, 3]) {
      for (const publishedBefore of [false, true]) {
        for (const stale of [false, true]) {
          for (const checking of [false, true]) {
            for (const unread of [false, true]) {
              const s = { state, behind, team_changes: teamChanges, published_before: publishedBefore, stale };
              const r = rowState(s, checking, unread);
              assert.equal(typeof r.pill.words, 'string', JSON.stringify(s));
              assert.ok(r.pill.words && TONES.has(r.pill.tone), JSON.stringify(r));
              // Only a fresh read is blue or yellow.
              if (unread) assert.equal(r.pill.words, 'check failed');
              if (unread || stale) assert.ok(['danger', 'neutral'].includes(r.pill.tone));
              seen += 1;
            }
          }
        }
      }
    }
  }
}
assert.equal(seen, 5 * 4 * 2 * 2 * 2 * 2 * 2);

const fresh = (s) => rowState(s, false, false);
assert.deepEqual(fresh({ state: 'up_to_date', behind: 0 }), { meta: '', pill: { words: 'Up to date', tone: 'accent' }, aged: true });
// A team change stands in for the count, never beside it.
assert.deepEqual(fresh({ state: 'behind', behind: 3, team_changes: 1 }).pill, { words: 'Team changed', tone: 'attention' });
assert.deepEqual(fresh({ state: 'behind', behind: 3, team_changes: 0 }).pill, { words: '3 to publish', tone: 'attention' });
assert.deepEqual(fresh({ state: 'behind', behind: null, published_before: false }).pill, { words: 'Never published', tone: 'attention' });
assert.deepEqual(fresh({ state: 'behind', behind: null, published_before: true }).pill, { words: 'To publish', tone: 'attention' });
// A saved row past its time keeps its words in the line.
assert.deepEqual(rowState({ state: 'behind', behind: 1, stale: true }, false, false),
  { meta: '1 to publish', pill: { words: 'stale', tone: 'neutral' }, aged: true });
assert.deepEqual(rowState({ state: 'error' }, false, false),
  { meta: 'Could not check', pill: { words: 'unknown', tone: 'neutral' }, aged: true });
assert.deepEqual(rowState({}, true, false), { meta: 'Checking…', pill: { words: 'unknown', tone: 'neutral' }, aged: false });
