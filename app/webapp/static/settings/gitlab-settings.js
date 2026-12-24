/* Settings › GitLab: Test connection. The server reads only the saved host,
 * group and token location, and answers with one state, the sign-in it used
 * and the user it reached. It never sends the token.
 */

import { els } from '../state.js';
import { jsonApi } from '../api.js';
import { runBusy } from '../_vendored/controls/button/busy.js';

const _STATE_WORD = {
  ok: 'OK',
  no_glab: 'glab is missing',
  no_sign_in: 'No token or sign-in',
  rejected: 'Token rejected',
  unreachable: 'Wrong host or unreachable',
  location_missing: 'Token location not found',
  location_unusable: 'Token location unusable',
  group_unreadable: 'Group not readable',
  unknown: 'Unknown',
};

function showResult(body) {
  const state = _STATE_WORD[body.state] ? body.state : 'unknown';
  const parts = [_STATE_WORD[state] + (state === 'ok' ? ' as ' + body.user : '') + ': ' + (body.detail || '')];
  if (body.source) parts.push('Sign-in used: ' + body.source + '.');
  const out = els.gitlabTestResult;
  out.textContent = parts.join('. ').replace(/\.\.(\s|$)/g, '.$1');
  out.dataset.state = state;
  out.hidden = false;
  return state;
}

async function testConnection(settled) {
  const out = await runBusy(els.gitlabTest, async function () {
    els.gitlabTestResult.hidden = true;
    await settled();
    return showResult(await jsonApi('/api/gitlab/test', { method: 'POST' }));
  }, {
    done: function (state) { return 'GitLab test: ' + _STATE_WORD[state]; },
    fail: 'Test failed',
  });
  if (!out.ok && !out.ignored) {
    showResult({ state: 'unknown', detail: (out.error && out.error.message) || 'The test could not run.' });
  }
}

export function wireGitlabTest(settled) {
  if (els.gitlabTest) els.gitlabTest.addEventListener('click', function () { testConnection(settled); });
}
