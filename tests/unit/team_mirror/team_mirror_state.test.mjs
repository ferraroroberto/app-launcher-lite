// Unit pin for a linked Team mirrors row's state pill: team-mirror-state.js
// rowState. Every combination of state, counts, staleness, a running check and
// a failed one gives exactly one pill, in the first-match order the module
// names. Runs under plain Node; invoked by tests/unit/team_mirror/test_team_mirror_state_js.py.

import assert from 'node:assert/strict';

const { originWords, rowState, sinceWords } = await import('../../../app/webapp/static/apps/team-mirror-state.js');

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

// The Publish sheet's count: no record and a lost record are said apart.
assert.equal(sinceWords({ new_commits: 1, publish_recorded: true }), '1 commit since the last publish');
assert.equal(sinceWords({ new_commits: 0, publish_recorded: true }), '0 commits since the last publish');
assert.equal(sinceWords({ new_commits: null, publish_recorded: false }), 'first publish');
assert.equal(sinceWords({ new_commits: null, publish_recorded: true }), 'previous publish point unknown');

// The sheet's line on the app's own copy: a lag names its count and the pull,
// and a fetch that failed says unknown, never current.
for (const origin of [undefined, { state: 'current' }, { state: 'no_origin' }]) assert.equal(originWords('x', origin), '');
assert.equal(originWords('x', { state: 'behind', behind: 2 }),
  'Your copy of x is 2 commits behind its origin. Pull it, then preview again.');
const unread = { state: 'unknown', behind: 0, reason: 'its origin could not be fetched' };
assert.equal(originWords('x', unread), 'Whether your copy of x is current is unknown: its origin could not be fetched.');
assert.match(originWords('x', { ...unread, behind: 1 }), /unknown: .* already 1 commit behind its origin\. Pull it/);

// Publish all (team-mirror-plan.js): behind apps are planned with or without
// team changes, every tap with nothing to run has a reason, and a privacy match
// is skipped, never published over.
const plan = await import('../../../app/webapp/static/apps/team-mirror-plan.js');
const linked = { team_url: 'https://forge.test/team/x.git' };
const rows = [
  { project: 'a', link: linked, status: { state: 'behind', behind: 3, team_changes: 0 } },
  { project: 'b', link: linked, status: { state: 'behind', behind: 1, team_changes: 2, stale: true } },
  { project: 'c', link: linked, status: { state: 'up_to_date', behind: 0 } },
  { project: 'd', link: null, status: { state: 'not_linked' } },
];
assert.deepEqual(plan.planRows(rows).map((r) => r.project), ['a', 'b']);
assert.equal(plan.planLine(rows[0].status), '3 commits to publish');
assert.equal(plan.planLine(rows[1].status), '1 commit to publish · 2 team changes will be replaced');
assert.equal(plan.planLine({ state: 'behind', behind: null }), 'first publish');
assert.equal(plan.nothingReason([rows[3]], new Set(), new Set()), 'Nothing to publish: no app is linked to a team repo yet');
assert.equal(plan.nothingReason([rows[2], { ...rows[0], status: { state: 'error' } }, { ...rows[1], project: 'e' }],
  new Set(['e']), new Set()), 'Nothing to publish: 1 up to date, 1 still checking, 1 could not be checked, refresh to try again');
assert.deepEqual(plan.afterCheck(null), { end: { key: 'failed', reason: 'the check got no answer' } });
assert.deepEqual(plan.afterCheck({ state: 'up_to_date' }), { end: { key: 'current' } });
assert.deepEqual(plan.afterCheck({ state: 'behind', team_changes: 2 }), { go: true });
assert.deepEqual(plan.afterPublish({ result: 'blocked', scan: { state: 'blocked', findings: [{}] } }),
  { key: 'skipped', reason: 'privacy match, open it to review' });
assert.equal(plan.afterPublish({ result: 'blocked', scan: { state: 'unknown', findings: [] } }).key, 'skipped');
assert.deepEqual(plan.afterPublish({ result: 'merged' }), { key: 'merged' });
assert.deepEqual(plan.afterPublish({ result: 'up_to_date', origin: { state: 'current' } }), { key: 'current' });
assert.equal(plan.afterPublish({ result: 'up_to_date', origin: unread }).key, 'skipped');
assert.equal(plan.afterPublish({ result: 'merge_queued', url: 'u' }).key, 'open');
assert.deepEqual(plan.afterPublish({ result: 'no_identity', error: 'set git' }), { key: 'failed', reason: 'set git' });
assert.deepEqual(plan.tally([{ project: 'a', key: 'failed' }, { project: 'b', key: 'merged' }, { project: 'c', key: 'failed' }]),
  [{ key: 'merged', count: 1, names: ['b'] }, { key: 'failed', count: 2, names: ['a', 'c'] }]);
// A transport error is tried once more, after the rest; anything else is not.
const ends = {
  a: [{ key: 'failed', reason: 'hung up', transport: true }, { key: 'merged', url: 'u' }],
  b: [{ key: 'failed', reason: 'refused', transport: false }],
  c: [{ key: 'failed', reason: 'reset', transport: true }, { key: 'failed', reason: 'early EOF', transport: true }],
  d: [{ key: 'failed', reason: 'timed out', transport: true }, { key: 'failed', reason: 'refused' }],
};
const tried = [];
const shown = {};
await plan.runWithRetry(['a', 'b', 'c', 'd'],
  async function (item, again) { tried.push(item + (again ? '+' : '')); return ends[item][again ? 1 : 0]; },
  function (item, step, extra) { shown[item] = (shown[item] || []).concat([[step, extra.reason]]); });
assert.deepEqual(tried, ['a', 'b', 'c', 'd', 'a+', 'c+', 'd+']);
assert.deepEqual(shown.a, [['retrying', 'will retry after the rest · hung up'],
  ['merged', 'retried and published · first try: hung up']]);
assert.deepEqual(shown.b, [['failed', 'refused']]);
assert.deepEqual(shown.c.at(-1), ['failed', 'failed twice: reset · then: early EOF']);
assert.deepEqual(shown.d.at(-1), ['failed', 'retried after: timed out · refused']);
assert.deepEqual(plan.afterCheck({ state: 'error', error: 'hung up', transport: true }),
  { end: { key: 'failed', reason: 'could not check the team repo: hung up', transport: true } });
// A finished row never repeats its plan.
const planned = { behind: 4 };
assert.equal(plan.rowLine({ step: 'waiting', status: planned }), '4 commits to publish');
assert.equal(plan.rowLine({ step: 'merged', status: planned }), 'published');
assert.equal(plan.rowLine({ step: 'current', status: planned }), 'nothing to publish');
