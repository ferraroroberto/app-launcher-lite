// Unit pin for the Board poll's read budget: a hung read fails at the budget
// instead of holding the single-flight poll, aborted when it is a plain fetch
// and raced when it takes the boot prefetch (which a signal would bypass).
// Synthetic data only. Plain Node against the real ES module, browser globals
// stubbed first. Invoked by tests/unit/board/test_board_read_budget.py.

import assert from 'node:assert/strict';
import '../../js/_browser_stubs.mjs';

let runBudget = null;
const fetches = [];
globalThis.window = {
  setTimeout: (fn) => { runBudget = fn; return 1; },
  clearTimeout: () => { runBudget = null; },
};
globalThis.fetch = (path, opts) => {
  fetches.push({ path, signal: opts.signal });
  if (path === '/api/ok') {
    return Promise.resolve({ status: 200, ok: true, json: async () => ({ lanes: 5 }) });
  }
  return new Promise((_, reject) => {
    opts.signal.addEventListener('abort', () => reject(new Error('aborted')));
  });
};

const { budgetedJsonApi } = await import('../../../app/webapp/static/board/board-read.js');

// A read that answers in time resolves and leaves no budget timer behind.
assert.deepEqual(await budgetedJsonApi('/api/ok'), { lanes: 5 });
assert.equal(runBudget, null);

// A hung read fails once the budget runs out, and its request is aborted.
const hung = budgetedJsonApi('/api/board', { headers: { 'X-Board-View': '1' } });
await Promise.resolve();
runBudget();
await assert.rejects(hung, /took over 20 s/);
assert.equal(fetches.at(-1).signal.aborted, true);

// The read that takes the boot prefetch sends nothing of its own and still
// fails at the budget while the prefetch hangs.
const sent = fetches.length;
window.__bootPrefetch = { '/api/board': { at: performance.now(), res: new Promise(() => {}) } };
const boot = budgetedJsonApi('/api/board');
await Promise.resolve();
runBudget();
await assert.rejects(boot, /took over 20 s/);
assert.equal(fetches.length, sent, 'the boot read took the prefetch, not a new request');
