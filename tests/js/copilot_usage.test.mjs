// Unit pin for the Usage card's reading logic (copilot-usage.js): tone by
// pace, the pace words, the UTC reset label, an unknown plan never shown
// as 0%, and this machine's line kept beside it. Invoked by tests/unit/core/test_copilot_usage_js.py.

import assert from 'node:assert/strict';
import './_browser_stubs.mjs';

const m = await import('../../app/webapp/static/shell/copilot-usage.js');

// Colour follows pace: under or on it accent, ahead attention, 90%+ danger.
assert.equal(m.usageTone(20, 50), 'accent');
assert.equal(m.usageTone(50, 50), 'accent');
assert.equal(m.usageTone(51, 50), 'attention');
assert.equal(m.usageTone(90, 99), 'danger');
assert.equal(m.usageTone(null, 50), 'none');

const ok = { state: 'ok', used_pct: 60, pace_pct: 40, used_credits: 180, allowance: 300,
  today_credits: 4.25, scope: 'this machine', source: 'a log', reset_at: '2026-12-01T00:00:00+00:00' };
assert.equal(m.paceSummary(ok), 'ahead of pace');
assert.equal(m.paceSummary({ ...ok, used_pct: 10 }), 'under pace');
assert.equal(m.paceSummary({ state: 'unknown' }), '');

// The reset day is the UTC one, whatever the viewer's zone.
assert.equal(m.resetLabel('2026-12-01T00:00:00+00:00'), 'resets Dec 1');
assert.equal(m.resetLabel('not a date'), '');

assert.equal(m.formatCredits(4.25), '4.3');
assert.equal(m.formatCredits(1234.4), '1,234');
assert.equal(m.footerText(ok), '4.3 credits today on this machine.');
// A plan nobody could read says so, and this machine's line still shows.
const planUnknown = { state: 'unknown', reason: 'no plan cached', today_credits: 2, allowance: 300,
  pace_pct: 40, source: 'a plan', scope: 'the plan' };
assert.equal(m.footerText(planUnknown), 'Plan usage unknown: no plan cached. 2 credits today on this machine.');
assert.equal(m.paceSummary(planUnknown), '');
assert.match(m.rowTitle(planUnknown), /Allowance from Settings: 300/);
assert.equal(m.footerText({ ...planUnknown, today_credits: null, today_state: 'unknown', today_reason: 'locked' }),
  'Plan usage unknown: no plan cached. This machine: unknown, locked.');
assert.equal(m.footerText({ state: 'pending' }), '–');
assert.match(m.rowTitle(ok), /180 of 300 AI credits used this month on the plan/);
assert.match(m.rowTitle({ ...ok, machine_month_credits: 12 }), /12 credits this month on this machine/);

// The details sheet writes the same figures out; an unreadable plan says
// unknown with its reason and never shows a used count.
assert.deepEqual(m.detailRows(ok).slice(0, 3), [
  ['Used this month', '180 of 300 AI credits'], ['Month gone', '40%'], ['Allowance', 'resets Dec 1']]);
assert.deepEqual(m.detailRows({ ...ok, machine_month_credits: 12 }).find(function (r) { return r[0] === 'This machine this month'; }),
  ['This machine this month', '12 credits']);
const unknownRows = m.detailRows(planUnknown);
assert.deepEqual(unknownRows[0], ['Plan usage', 'Unknown', 'no plan cached']);
assert.ok(!unknownRows.some(function (r) { return r[0] === 'Used this month'; }));
assert.deepEqual(m.detailRows({ state: 'pending' }), [['Plan usage', 'Still reading the plan']]);
assert.deepEqual(m.detailRows(null), [['Plan usage', 'Still reading the plan']]);

// A figure this machine has run ahead of says when it was fetched.
const behind = { ...ok, as_of: '2026-12-01T06:17:10+00:00', plan_behind: true };
const asOf = m.asOfLabel(behind.as_of);
assert.match(asOf, /^(Nov 30|Dec 1), \d\d:\d\d$/);
assert.equal(m.asOfLabel(''), '');
assert.equal(m.footerText(behind),
  '4.3 credits today on this machine. Plan figure as of ' + asOf + ", before this machine's latest usage.");
assert.equal(m.footerText({ ...behind, plan_behind: false }), '4.3 credits today on this machine.');
assert.deepEqual(m.detailRows(behind)[1], ['Plan figure as of', asOf]);

// A plan figure below what this machine had logged by then stays shown, with a note.
const lags = { ...behind, plan_lags: true, plan_note: 'the plan figure may lag' };
assert.deepEqual(m.detailRows(lags)[2], ['Plan figure', 'May lag', 'the plan figure may lag']);
assert.ok(!m.detailRows(behind).some(function (r) { return r[0] === 'Plan figure'; }));

// The headline percentage never reads 0% for real usage: under 1% says "<1%",
// and the meter's aria value keeps the exact number.
function fakeNode() {
  const attrs = {};
  return {
    dataset: {}, style: {}, textContent: '', title: '', attrs,
    appendChild() {}, replaceChildren() {},
    setAttribute(k, v) { attrs[k] = v; }, removeAttribute(k) { delete attrs[k]; },
  };
}
function renderPct(usedPct) {
  const bar = fakeNode(); const pct = fakeNode();
  const parts = { '.um-row': fakeNode(), '.um-bar': bar, '.um-pct': pct, '.um-reset': fakeNode() };
  const meter = { removeAttribute() {}, querySelector: (sel) => parts[sel] };
  // The stub's document is a Proxy that ignores assignments, so swap the whole object.
  globalThis.document = { getElementById: (id) => (id === 'codingUsage' ? meter : fakeNode()), createElement: fakeNode };
  m.renderUsage({ ...ok, used_pct: usedPct });
  return { text: pct.textContent, now: bar.attrs['aria-valuenow'] };
}
assert.equal(renderPct(0.183).text, '<1%');
assert.equal(renderPct(0.2).text, '<1%');
assert.equal(renderPct(0).text, '0%');
assert.equal(renderPct(1.2).text, '1%');
assert.equal(renderPct(60).text, '60%');
assert.equal(renderPct(0.183).now, '0.183');

console.log('OK');
