/* The Board poll's read, with a time budget. */

import { bootPrefetchPending, jsonApi } from '../api.js';

// A read past this is a failure, not a wait: the single-flight read would
// otherwise hold every later poll behind one stalled request (a phone whose
// tunnel dropped it) with no sign that the Board is not current. Well over a
// cold server build, which waits on the session-host and every state file.
const BOARD_READ_BUDGET_MS = 20000;

// jsonApi() with the read budget above. A plain timer, not
// AbortSignal.timeout(), so a test's fake clock can run it out. The boot
// prefetch is taken only by a read that carries no signal, so that read is
// raced against the budget instead of aborted: it still fails in time.
export async function budgetedJsonApi(path, opts) {
  const ctrl = !opts && bootPrefetchPending(path) ? null : new AbortController();
  let timer;
  const budget = new Promise(function (_, reject) {
    timer = window.setTimeout(function () {
      if (ctrl) ctrl.abort();
      reject(new Error('The Board read took over ' + BOARD_READ_BUDGET_MS / 1000 + ' s'));
    }, BOARD_READ_BUDGET_MS);
  });
  const read = jsonApi(path, ctrl ? Object.assign({}, opts, { signal: ctrl.signal }) : opts);
  // The losing promise's rejection is already handled by the race.
  read.catch(function () {});
  try {
    return await Promise.race([read, budget]);
  } finally {
    window.clearTimeout(timer);
  }
}
