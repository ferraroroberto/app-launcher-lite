/* What a publish run says: its counts, its times and the word for every state.
 *
 * Kept free of the DOM so a plain-Node test walks it
 * (tests/unit/package_sync/package_publish_steps.test.mjs). A run is the server's
 * (src/progress/step_tracker.py): one item per release with its steps, and one
 * result per release that ended.
 */

const SEP = '\u00a0· ';

const STEP_WORDS = {
  waiting: ['waiting', 'neutral'], running: ['running…', 'neutral'], done: ['done', 'accent'],
  failed: ['failed', 'danger'], unknown: ['unknown', 'attention'], 'not-run': ['not run', 'neutral'],
};
const RESULT_WORDS = {
  published: ['published', 'accent'], 'tag-only': ['tag only', 'attention'], skipped: ['skipped', 'attention'],
  unknown: ['unknown', 'attention'], refused: ['refused', 'danger'], failed: ['failed', 'danger'],
};

export function stepWord(state) {
  return STEP_WORDS[state] || STEP_WORDS.unknown;
}

export function isRunning(run) {
  return !!(run && run.started_at && !run.finished_at);
}

// The run's releases; a run that has not counted them yet has none.
export function itemsOf(run) {
  return (run && run.items) || [];
}

export function resultOf(run, item) {
  return ((run && run.results) || []).find(function (r) { return r.tag === item.id; }) || null;
}

// One release's word: how it ended, else whether it is the one being sent.
export function itemWord(run, item) {
  const result = resultOf(run, item);
  if (result) return RESULT_WORDS[result.state] || RESULT_WORDS.unknown;
  if (!isRunning(run)) return STEP_WORDS['not-run'];
  return run.current === item.id ? ['publishing…', 'neutral'] : STEP_WORDS.waiting;
}

// "24s" or "1m 12s": a step is short, so its seconds always show.
export function took(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? s + 's' : Math.floor(s / 60) + 'm ' + (s % 60) + 's';
}

// The time between two stamps, up to `now` (ms) while the second is missing; '' before the first.
export function between(start, end, now) {
  const from = Date.parse(start || '');
  if (isNaN(from)) return '';
  const to = end ? Date.parse(end) : now;
  return isNaN(to) ? '' : took((to - from) / 1000);
}

// How long one release has taken, from its first step to its last.
export function itemTime(run, item, now) {
  const begun = item.steps.filter(function (s) { return s.started_at; });
  if (!begun.length) return '';
  const last = begun[begun.length - 1];
  return between(begun[0].started_at, resultOf(run, item) || !isRunning(run) ? last.finished_at : null, now);
}

// "1 of 2", or '' while the releases are not counted yet.
export function countWords(run) {
  const n = itemsOf(run).length;
  return n ? Math.min(run.done + 1, n) + ' of ' + n : '';
}

// The card's one line while a run is out: the release, its step and its time.
export function liveWords(run, now) {
  const item = itemsOf(run).find(function (i) { return i.id === run.current; });
  if (!item) return { words: 'Checking both hosts…', time: '' };
  const words = [item.name, run.step ? run.step.charAt(0).toLowerCase() + run.step.slice(1) : ''].filter(Boolean);
  return { words: words.join(SEP), time: itemTime(run, item, now) };
}

// A run is kept in the app's memory only, so a restart during one leaves no record of its end.
export const LOST = 'How the publish ended is unknown: the app restarted. Check reads both hosts again';

// The sheet's line under its title; `time` is drawn inside it, between `words` and `after`.
export function introWords(run, now) {
  if (isRunning(run)) {
    const count = countWords(run);
    return { words: count ? 'Publishing ' + count : 'Checking both hosts', time: between(run.started_at, null, now),
      after: '. You can close this sheet; the publish goes on.' };
  }
  const items = itemsOf(run);
  if (!run.finished_at) return { words: LOST + '.', time: '', after: '' };
  if (run.error) return { words: 'The publish stopped: ' + run.error, time: '', after: '' };
  if (!items.length) return { words: 'Nothing to publish: it is already in sync.', time: '', after: '' };
  const t = totals(run).filter(function (x) { return x.state !== 'published'; });
  return {
    words: 'Done: ' + items.length + (items.length === 1 ? ' release' : ' releases') + ' run in ' +
      between(run.started_at, run.finished_at, now) +
      t.map(function (x) { return ', ' + x.names.length + ' ' + x.word; }).join('') + '.',
    time: '', after: '',
  };
}

// The totals after a run, each with the releases it names, the good end first.
export function totals(run) {
  const names = {};
  itemsOf(run).forEach(function (item) {
    const result = resultOf(run, item);
    const state = result ? (RESULT_WORDS[result.state] ? result.state : 'unknown') : 'not-run';
    (names[state] = names[state] || []).push(item.name);
  });
  return [...Object.keys(RESULT_WORDS), 'not-run'].filter(function (k) { return names[k]; }).map(function (k) {
    const word = RESULT_WORDS[k] || STEP_WORDS[k];
    return { state: k, word: word[0], tone: word[1], names: names[k] };
  });
}

// A release's own reason, for an end that no step's reason already says.
export function itemReason(run, item) {
  const result = resultOf(run, item);
  if (!result || result.state === 'published' || item.steps.some(function (s) { return s.reason; })) return '';
  return result.detail || '';
}
