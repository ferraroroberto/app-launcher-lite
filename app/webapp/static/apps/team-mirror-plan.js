/* What Publish all would do, and what each app's run ended in.
 *
 * Kept free of the DOM so a plain-Node test walks it
 * (tests/unit/team_mirror/team_mirror_state.test.mjs). Publish all takes every linked app its
 * last read found behind, team changes or not: the run checks each one again
 * first, so the plan is what the list knew when the sheet opened.
 */

function count(n, one, many) {
  return n + ' ' + (n === 1 ? one : many);
}

// The linked rows Publish all would take, in the list's order.
export function planRows(rows) {
  return rows.filter(function (r) { return !!r.link && !!r.status && r.status.state === 'behind'; });
}

// One app's planned action, from its last read status.
export function planLine(s) {
  const parts = [];
  if (s.behind != null) parts.push(count(s.behind, 'commit', 'commits') + ' to publish');
  else parts.push(s.published_before ? 'changes to publish' : 'first publish');
  if (s.team_changes) parts.push(count(s.team_changes, 'team change', 'team changes') + ' will be replaced');
  return parts.join(' · ');
}

// The line under a row in the sheet: its reason, else the plan until it ends,
// and then what it ended in, never the plan it has already carried out.
export function rowLine(item) {
  if (item.reason) return item.reason;
  if (item.step === 'merged') return 'published';
  if (item.step === 'current') return 'nothing to publish';
  return planLine(item.status);
}

// Why a tap on Publish all has nothing to run, in one line. `checking` and
// `unread` are the projects whose check is out or got no answer.
export function nothingReason(rows, checking, unread) {
  const linked = rows.filter(function (r) { return !!r.link; });
  if (!linked.length) return 'Nothing to publish: no app is linked to a team repo yet';
  const n = { current: 0, checking: 0, unknown: 0 };
  linked.forEach(function (r) {
    const state = r.status && r.status.state;
    if (checking.has(r.project)) n.checking += 1;
    else if (state === 'up_to_date' && !unread.has(r.project)) n.current += 1;
    else n.unknown += 1;
  });
  const parts = [];
  if (n.current) parts.push(n.current + ' up to date');
  if (n.checking) parts.push(n.checking + ' still checking');
  if (n.unknown) parts.push(n.unknown + ' could not be checked, refresh to try again');
  return 'Nothing to publish: ' + parts.join(', ');
}

// What a row's fresh check means for the run: `go` publishes, otherwise `end`
// is the app's final result.
export function afterCheck(s) {
  if (!s) return { end: { key: 'failed', reason: 'the check got no answer' } };
  if (s.state === 'up_to_date') return { end: { key: 'current' } };
  if (s.state === 'behind') return { go: true };
  const why = s.error ? ': ' + s.error : '';
  return { end: { key: 'failed', reason: 'could not check the team repo' + why, transport: !!s.transport } };
}

// A publish answer as the app's final result. A privacy match is never
// published over: that app is skipped for its own sheet.
export function afterPublish(r) {
  if (r.result === 'merged') return { key: 'merged' };
  if (r.result === 'up_to_date') {
    // An app whose origin was not read is never reported as current.
    if (r.origin && r.origin.state === 'unknown') {
      return { key: 'skipped', reason: 'nothing to publish from this copy, whether it is current is unknown' };
    }
    return { key: 'current' };
  }
  if (r.result === 'pr_opened' || r.result === 'merge_queued' || r.result === 'merge_unconfirmed' ||
      r.result === 'branch_pushed') {
    const why = { merge_queued: 'set to merge when its pipeline passes', branch_pushed: 'pushed to a branch' }[r.result];
    return { key: 'open', reason: r.note || why || 'not merged', url: r.url };
  }
  if (r.result === 'blocked') {
    const unknown = r.scan && r.scan.state === 'unknown' && !(r.scan.findings || []).length;
    return { key: 'skipped', reason: unknown ? 'privacy scan could not run, open it to review' : 'privacy match, open it to review' };
  }
  if (r.result === 'needs_confirmation') return { key: 'skipped', reason: 'the team repo changed again, open it to review' };
  return { key: 'failed', reason: r.error || 'not published' };
}

// The final result of an app tried again after a transport error: `first` is
// that failure, `second` what the retry ended in.
export function afterRetry(first, second) {
  if (second.key === 'merged') {
    return { key: 'merged', reason: 'retried and published · first try: ' + first.reason, url: second.url };
  }
  if (second.key === 'failed' && second.transport) {
    return { key: 'failed', reason: 'failed twice: ' + first.reason + ' · then: ' + second.reason };
  }
  return {
    key: second.key,
    reason: 'retried after: ' + first.reason + (second.reason ? ' · ' + second.reason : ''),
    url: second.url,
  };
}

// Runs every app in order, then once more, after the rest, each one a transport
// error failed. `attempt(item, again)` ends in {key, reason, url, transport};
// `show(item, step, extra)` puts that on the app's row.
export async function runWithRetry(items, attempt, show) {
  const again = [];
  for (const item of items) {
    const end = await attempt(item, false);
    if (end.transport) {
      again.push({ item: item, first: end });
      show(item, 'retrying', { reason: 'will retry after the rest · ' + end.reason });
    } else {
      show(item, end.key, { reason: end.reason, url: end.url });
    }
  }
  for (const r of again) {
    const end = afterRetry(r.first, await attempt(r.item, true));
    show(r.item, end.key, { reason: end.reason, url: end.url });
  }
}

// A step's chip: the words and tone a row shows while waiting, running or done.
export const STEP_CHIP = {
  waiting: ['waiting', 'neutral'],
  checking: ['checking…', 'neutral'],
  publishing: ['publishing…', 'neutral'],
  retrying: ['retrying', 'attention'],
  merged: ['merged', 'accent'],
  current: ['up to date', 'accent'],
  open: ['request open', 'attention'],
  skipped: ['skipped', 'attention'],
  failed: ['failed', 'danger'],
};

// The end-of-run totals, each with the apps it names, in STEP_CHIP's order.
export function tally(results) {
  const out = [];
  ['merged', 'current', 'open', 'skipped', 'failed'].forEach(function (key) {
    const names = results.filter(function (r) { return r.key === key; }).map(function (r) { return r.project; });
    if (names.length) out.push({ key: key, count: names.length, names: names });
  });
  return out;
}
