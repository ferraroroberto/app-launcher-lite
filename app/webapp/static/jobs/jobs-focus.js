/* The Jobs list narrowed to what the page header counts, "failing" or "not
 * firing", with a line above it that says so and gives the whole list back.
 *
 * The narrowing ends by itself once no job matches, so a list never sits empty
 * because the trouble it was opened for is over.
 *
 * The line is built here, not in the page, so the first load does not carry it.
 */

import { els } from '../state.js';
import { el, revealInCard } from '../widgets/dom-utils.js';
import { plural } from '../shared/format.js';
import { jobFailing, jobNotFiring } from '../shared/job-exceptions.js';

const FOCUS = {
  failing: { match: jobFailing, words: 'failing' },
  'not-firing': { match: jobNotFiring, words: 'not firing' },
};

let focus = null;
let line = null;
let text = null;

// Placed above the list once, as the tab is wired; `onClear` redraws the list.
export function wireJobsFocus(onClear) {
  line = el('div', 'row muted jobs-focus');
  line.id = 'jobsFocus';
  line.hidden = true;
  line.setAttribute('role', 'status');
  text = el('span', 'small');
  text.id = 'jobsFocusText';
  const clear = el('button', 'button-ghost', 'Show all');
  clear.id = 'jobsFocusClear';
  clear.type = 'button';
  clear.dataset.track = 'jobs.focus-clear';
  clear.addEventListener('click', function () {
    setJobsFocus(null);
    onClear();
  });
  line.append(text, clear);
  els.jobsList.before(line);
}

export function revealJobsFocus() {
  revealInCard(line);
}

export function jobsInFocus(kind, jobs) {
  return jobs.filter(FOCUS[kind].match);
}

// Null gives the whole list back; the caller redraws it.
export function setJobsFocus(kind) {
  focus = kind;
  if (!kind) line.hidden = true;
}

// The rows the list draws, and the line above them brought in step.
export function focusJobs(jobs) {
  const hits = focus ? jobsInFocus(focus, jobs) : [];
  if (!hits.length) focus = null;
  line.hidden = !focus;
  if (!focus) return jobs;
  text.textContent = 'Showing ' + plural(hits.length, 'job', 'jobs') + ' ' + FOCUS[focus].words;
  return hits;
}
