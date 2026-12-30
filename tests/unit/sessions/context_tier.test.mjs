// Unit pin for the colour tiers of a context figure (format.js contextTier):
// orange above 30, red above 50, both edges exclusive. Runs under plain Node;
// invoked by tests/unit/sessions/test_context_tier.py.

import assert from 'node:assert/strict';

const { contextTier } = await import('../../../app/webapp/static/shared/format.js');

assert.equal(contextTier(29), 'good');
assert.equal(contextTier(30), 'good');
assert.equal(contextTier(31), 'warn');
assert.equal(contextTier(49), 'warn');
assert.equal(contextTier(50), 'warn');
assert.equal(contextTier(51), 'danger');
assert.equal(contextTier(null), 'muted');
assert.equal(contextTier(NaN), 'muted');

console.log('OK');
