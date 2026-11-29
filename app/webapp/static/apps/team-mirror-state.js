/* The context line and the one state pill of a linked Team mirrors row.
 *
 * Kept free of the DOM so a plain-Node test walks every state
 * (tests/js/team_mirror_state.test.mjs). A row has exactly one pill: a second
 * one beside it read as a contradiction. Only a state just read is blue or
 * yellow: a saved one past its time, or whose check got no answer, keeps its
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
