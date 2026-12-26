/* The context line and the one state pill of a linked Team mirrors row, and the
 * Publish sheet's commit count and origin line.
 *
 * Kept free of the DOM so a plain-Node test walks every state
 * (tests/unit/team_mirror/team_mirror_state.test.mjs). A row has exactly one pill: a second
 * one beside it read as a contradiction. Only a state just read is accent (which
 * the row draws as a plain word) or yellow: a saved one past its time, or whose check got no answer, keeps its
 * words in the line beside a neutral or failed pill. The words are short so a
 * phone keeps them whole beside the age, the pill and two buttons.
 */

// The words and tone of a read state, first match wins: a team-side commit needs
// a look before anything else, so it stands in for the count.
export function stateWords(s) {
  if (s.state === 'up_to_date') return { words: 'Up to date', tone: 'accent' };
  if (s.team_changes) return { words: 'Team changed', tone: 'attention' };
  if (s.behind != null) return { words: s.behind + ' to publish', tone: 'attention' };
  return { words: s.published_before ? 'To publish' : 'Never published', tone: 'attention' };
}

// The Publish sheet's count, from a preview `p`: it starts where the PR text
// does, at the last publish sent. A recorded point the app's history no longer
// has is said as unknown, never as a first publish.
export function sinceWords(p) {
  if (p.new_commits != null) return p.new_commits + (p.new_commits === 1 ? ' commit' : ' commits') + ' since the last publish';
  return p.publish_recorded ? 'previous publish point unknown' : 'first publish';
}

// What the Publish sheet says about the app's own copy against its origin
// (`origin` of a preview or a publish answer); '' when there is nothing to say.
export function originWords(project, origin) {
  const o = origin || {};
  const lag = o.behind ? o.behind + (o.behind === 1 ? ' commit' : ' commits') + ' behind its origin' : '';
  if (o.state === 'behind') return 'Your copy of ' + project + ' is ' + lag + '. Pull it, then preview again.';
  if (o.state !== 'unknown') return '';
  const text = 'Whether your copy of ' + project + ' is current is unknown: ' + o.reason + '.';
  return lag ? text + ' It was already ' + lag + '. Pull it, then preview again.' : text;
}

// `s` is the row's status (possibly empty), `checking` whether its check is
// out, `unread` whether its last check got no answer. `aged` says the line
// carries the age of the check.
export function rowState(s, checking, unread) {
  const quiet = function (words) {
    return unread ? { words: 'check failed', tone: 'danger' } : { words: words, tone: 'neutral' };
  };
  if (s.state !== 'up_to_date' && s.state !== 'behind') {
    if (s.state === 'error') return { meta: 'Could not check', pill: quiet('unknown'), aged: true };
    return { meta: checking ? 'Checking…' : 'Not checked yet', pill: quiet('unknown'), aged: false };
  }
  const read = stateWords(s);
  if (unread || s.stale) return { meta: read.words, pill: quiet('stale'), aged: true };
  return { meta: '', pill: read, aged: true };
}
