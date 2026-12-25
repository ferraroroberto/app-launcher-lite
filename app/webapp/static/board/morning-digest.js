/* The Board's morning digest card, "Overnight since 22:00".
 *
 * The server says whether to offer it and lists what only it can: the night's
 * merged and failed journal entries and failed Jobs (GET /api/board's
 * `digest`, src/board/morning_digest.py). Every other number is drawn here
 * from the same payload and the same rules as the list it links to, so a count
 * cannot disagree with its list: red pipeline rows in MRs and jobs, sessions in
 * Bot's turn, the chief's unanswered questions and the owner checks waiting. A
 * source that could not be read says "?" and why, never zero. A zero that was
 * read is left out.
 *
 * The merged, failed and Job counts open their own groups at the foot of the
 * Done lane: the night since 22:00 is neither the lane's "closed today" rows
 * nor the Jobs that failed today. Counts are fleet-wide, so a tap clears the
 * project filter first.
 *
 * Dismiss, or a submitted answer sheet, stamps the card read on the server:
 * every device drops it until the next morning.
 *
 * The card's contents are built here on first use, so the page itself carries
 * only its empty root.
 */

import { els, state } from '../state.js';
import { apiFailToast, jsonApi } from '../api.js';
import { el } from '../widgets/dom-utils.js';
import { actionRow } from '../widgets/action-rows.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { isOffBoard } from '../shared/session-kinds.js';
import { fmtCardStamp, newestDateFirst, plural } from '../shared/format.js';
import { openChiefAnswers } from '../shell/lazy-views.js';
import { setTab } from '../tabs.js';
import { isFinishedCard, renderBoard } from './board.js';
import { AttentionState } from './attention-state.js';
import { allJobs, answeringRefs } from './answer-jobs.js';
import { boardRepoFilter, clearBoardRepoFilter, matchesRepoFilter } from './board-dispatch.js';
import { answeredKeys, itemKey } from './chief/chief-keys.js';
import { chevron, chiefRunState, openOwnerAnswersAt } from './chief/chief-plan.js';
import { waitingOwnerItems } from './owner/owner-checks.js';
import { ownerGroup, ownerSection } from './owner/owner-needs.js';

const NAMED_REPOS = 2;
// The counts whose list is an overnight group of their own, and its heading.
const NIGHT_GROUPS = [['merged', 'Merged overnight'], ['failed', 'Failed overnight'],
  ['jobs', 'Jobs failed overnight']];

const MARKUP = '<h3 id="boardDigestTitle" class="card-title board-digest-title">Overnight since 22:00</h3>'
  + '<div class="board-digest-counts">'
  + '<button data-track="board.digest-merged" type="button" class="button-surface board-digest-count" data-count="merged">'
  + icon('circle-check') + '<span></span></button>'
  + '<button data-track="board.digest-failed" type="button" class="button-surface board-digest-count" data-count="failed">'
  + icon('octagon-x') + '<span></span></button>'
  + '<button data-track="board.digest-jobs" type="button" class="button-surface board-digest-count" data-count="jobs">'
  + icon('activity') + '<span></span></button>'
  + '<button data-track="board.digest-pipelines" type="button" class="button-surface board-digest-count" data-count="pipelines">'
  + icon('git-pull-request') + '<span></span></button>'
  + '<button data-track="board.digest-sessions" type="button" class="button-surface board-digest-count" data-count="sessions">'
  + icon('hourglass') + '<span></span></button>'
  + '</div>'
  + '<p class="board-digest-unknown muted small" hidden></p>'
  + '<div class="board-digest-waiting" hidden>'
  + '<h4 class="board-digest-head"></h4>'
  + '<ul class="board-digest-list"></ul>'
  + '</div>'
  + '<div class="board-digest-actions">'
  + '<button data-track="board.digest-answer" type="button" class="button-tint board-digest-answer" hidden></button>'
  + '<button data-track="board.digest-dismiss" type="button" class="button-surface board-digest-dismiss">Dismiss</button>'
  + '</div>';

// The morning read on this page: a poll built before the stamp landed must not
// bring the card back.
let readMorning = null;
// The Done lane's overnight groups open on a count's tap, and stay while the
// card does.
let listOpen = false;
let listSig = '';
// What the last render drew, for the taps.
let view = null;
// The overnight groups' host at the foot of the Done lane, made with the card.
let nightHost = null;

// The card, filled and wired on the first morning there is one to show.
function builtCard() {
  const root = document.getElementById('boardDigest');
  if (!root || nightHost) return root;
  root.innerHTML = MARKUP;
  root.querySelectorAll('.board-digest-count').forEach(function (button) {
    button.addEventListener('click', function () { showList(button.dataset.count); });
  });
  root.querySelector('.board-digest-answer').addEventListener('click', openAnswers);
  root.querySelector('.board-digest-dismiss').addEventListener('click', markDigestRead);
  nightHost = el('div', 'board-done-overnight');
  els.boardColDone.querySelector('.collapse-body').appendChild(nightHost);
  return root;
}

// ------------------------------------------------------------- counts

function unknown(label, reason) {
  return { text: label + ' ?', tone: 'attention', reasons: [label + ': ' + reason] };
}

function journalCount(journal, kind) {
  if (journal.state !== 'ok') return unknown(kind, journal.reason || 'chief journal not read');
  const n = journal[kind].length;
  return n ? { text: n + ' ' + kind, tone: kind === 'failed' ? 'danger' : '', reasons: [] } : null;
}

function jobsCount(jobs) {
  const n = jobs.failed.length;
  if (!n) return jobs.reason ? unknown('jobs', jobs.reason) : null;
  return {
    text: plural(n, 'job', 'jobs') + ' failed',
    tone: 'danger',
    reasons: jobs.reason ? ['jobs: ' + jobs.reason] : [],
  };
}

// "a, b +2": which projects are red, short enough for one button.
function repoNames(cards) {
  const names = Array.from(new Set(cards.map(function (c) { return c.repo; })));
  const rest = names.length - NAMED_REPOS;
  return names.slice(0, NAMED_REPOS).join(', ') + (rest > 0 ? ' +' + rest : '');
}

// The pipeline rows MRs and jobs draws: red ones counted, unread projects said.
function pipelineCount(body) {
  const github = body.github || {};
  if (!github.fetched_at) return unknown('pipelines', github.error || 'GitLab not fetched yet');
  const rows = ((body.columns && body.columns.other) || []).filter(function (c) { return c.kind === 'ci'; });
  const red = rows.filter(function (c) { return c.state === AttentionState.FAILED; });
  const unread = rows.length - red.length;
  const gaps = [];
  if (github.error) gaps.push('pipelines: the last GitLab refresh failed');
  if (unread) gaps.push('pipelines: ' + plural(unread, 'project', 'projects') + ' not read');
  if (!red.length) {
    return gaps.length ? { text: 'pipelines ?', tone: 'attention', reasons: gaps } : null;
  }
  return {
    text: plural(red.length, 'pipeline', 'pipelines') + ' red (' + repoNames(red) + ')',
    tone: 'danger',
    reasons: gaps,
  };
}

// Bot's turn's own count: its sessions less the finished ones.
function sessionCount(body, liveRead) {
  if (!liveRead) return unknown('sessions', 'session-host unreachable');
  const n = ((body.columns && body.columns.claude_turn) || []).filter(function (c) {
    return !isOffBoard(c) && !isFinishedCard(c);
  }).length;
  return n ? { text: plural(n, 'session', 'sessions') + ' running', tone: '', reasons: [] } : null;
}

// ------------------------------------------------------------ waiting

function refRepo(ref) {
  const at = String(ref || '').indexOf('#');
  return at > 0 ? ref.slice(0, at) : '';
}

function questionLine(item) {
  const repo = item.repo || refRepo(item.ref);
  return (repo ? repo + ': ' : '') + (item.text || item.question || item.ref);
}

// The plan's questions, and the positions no device has answered, newest asked
// first, as the Chief's plan card lists them.
function openQuestions(plan, gaps) {
  if (plan.state !== 'ok') {
    if (plan.state !== 'empty') gaps.push('Chief questions unknown: the plan was not read.');
    return { items: [], open: [] };
  }
  const items = plan.waiting_on_owner || [];
  const answered = answeredKeys(plan);
  const open = items.map(function (_item, i) { return i; })
    .filter(function (i) { return answered.indexOf(itemKey(items[i], i)) === -1; })
    .sort(function (a, b) { return newestDateFirst(items[a].asked_at, items[b].asked_at) || a - b; });
  return { items: items, open: open };
}

function openOwnerChecks(body, answering, gaps) {
  const sec = ownerSection(body);
  if (!sec) return [];
  if (!sec.available) {
    gaps.push('Owner checks unknown: the list was not read.');
    return [];
  }
  const unread = (sec.unknown || []).length;
  if (unread) gaps.push('Owner checks: ' + plural(unread, 'repo', 'repos') + ' not read.');
  return waitingOwnerItems(body).filter(function (it) { return answering.indexOf(it.ref) === -1; });
}

// The first waiting decision picks the sheet: the chief's questions, else the
// first owner check's group. `count` is what that sheet will ask.
function answerTarget(body, questions, owner, answering) {
  if (questions.length) return { count: questions.length, questions: questions };
  if (!owner.length) return null;
  const group = ownerGroup(owner[0]);
  const asked = (ownerSection(body).items || []).filter(function (it) {
    return ownerGroup(it) === group && answering.indexOf(it.ref) === -1;
  });
  return { count: asked.length, ref: owner[0].ref, group: group };
}

// Everything the card shows, or null when there is nothing to say.
function digestView(body, liveRead) {
  const digest = body && body.digest;
  if (!digest || !digest.show || digest.morning === readMorning) return null;
  const counts = {
    merged: journalCount(digest.journal, 'merged'),
    failed: journalCount(digest.journal, 'failed'),
    jobs: jobsCount(digest.jobs),
    pipelines: pipelineCount(body),
    sessions: sessionCount(body, liveRead),
  };
  const plan = state.chiefPlan || { state: 'unavailable' };
  const answering = answeringRefs(allJobs(body.answer_jobs));
  const gaps = [];
  const asked = openQuestions(plan, gaps);
  const questions = asked.open;
  const owner = openOwnerChecks(body, answering, gaps);
  const lines = questions.map(function (i) { return questionLine(asked.items[i]); })
    .concat(owner.map(function (it) { return it.repo + ': ' + (it.title || it.ref); }));
  const anyCount = Object.keys(counts).some(function (key) { return counts[key]; });
  if (!anyCount && !lines.length && !gaps.length) return null;
  return {
    digest: digest, counts: counts, plan: plan, lines: lines, gaps: gaps,
    run: chiefRunState(body, liveRead), answer: answerTarget(body, questions, owner, answering),
  };
}

// ------------------------------------------------------------- render

// One overnight group's rows, each as {text, meta, ts, repo, open, label}.
function nightRows(digest, kind) {
  if (kind === 'jobs') {
    return digest.jobs.failed.map(function (job) {
      return {
        text: job.name || job.job_id, meta: 'job', ts: job.ts, repo: '',
        label: 'Open ' + (job.name || job.job_id) + ' in Jobs',
        open: function () { setTab('jobs'); },
      };
    });
  }
  return digest.journal[kind].map(function (entry) {
    return {
      text: entry.text || entry.ref, meta: entry.ref, ts: entry.ts, repo: refRepo(entry.ref),
      label: 'Open ' + (entry.ref || 'the entry') + ' on GitLab',
      open: entry.ref_url ? function () { window.open(entry.ref_url, '_blank', 'noopener'); } : null,
    };
  });
}

function paintCounts(root, counts) {
  const reasons = [];
  root.querySelectorAll('.board-digest-count').forEach(function (button) {
    const kind = button.dataset.count;
    const count = counts[kind];
    button.hidden = !count;
    if (!count) return;
    button.querySelector('span').textContent = count.text;
    button.dataset.tone = count.tone;
    button.title = count.reasons.join(' · ');
    // A night list with no row has nothing to open.
    const night = NIGHT_GROUPS.some(function (g) { return g[0] === kind; });
    button.disabled = night && !nightRows(view.digest, kind).length;
    count.reasons.forEach(function (r) {
      const same = r.replace(/^(merged|failed): /, 'journal: ');
      if (reasons.indexOf(same) === -1) reasons.push(same);
    });
  });
  // A phone has no hover, so why a count is "?" is also a line.
  const line = root.querySelector('.board-digest-unknown');
  line.textContent = reasons.join(' · ');
  line.hidden = !reasons.length;
}

function paintWaiting(root) {
  const box = root.querySelector('.board-digest-waiting');
  const n = view.lines.length;
  box.hidden = !n && !view.gaps.length;
  box.querySelector('.board-digest-head').textContent =
    'For you (' + (view.gaps.length ? (n ? n + '+' : '?') : n) + ')';
  const rows = view.lines.map(function (text) {
    const li = el('li', 'board-digest-line', text);
    li.title = text;
    return li;
  }).concat(view.gaps.map(function (text) { return el('li', 'board-digest-line is-gap', text); }));
  const list = box.querySelector('.board-digest-list');
  list.replaceChildren.apply(list, rows);
  const answer = root.querySelector('.board-digest-answer');
  answer.hidden = !view.answer;
  if (view.answer) answer.textContent = 'Answer ' + view.answer.count;
}

function entryRow(entry) {
  const row = actionRow({
    className: 'board-item board-digest-entry' + (entry.open ? ' is-link' : ''),
    title: entry.text,
    meta: entry.meta,
    tail: fmtCardStamp(entry.ts),
    label: entry.label,
    onMain: entry.open,
    inert: !entry.open,
    trailing: entry.open ? chevron('chevron-right', entry.open) : null,
  });
  if (entry.open) row.main.dataset.track = 'board.digest-entry';
  return row.li;
}

function entryGroup(kind, heading, entries) {
  const section = el('section', 'board-day');
  section.dataset.kind = kind;
  section.appendChild(el('h4', 'board-day-head', heading + ' (' + entries.length + ')'));
  const list = el('ul', 'card-list board-list');
  list.append.apply(list, entries.map(entryRow));
  section.appendChild(list);
  return section;
}

// The Done lane's overnight groups, narrowed by the project filter as the
// lane's own rows are (a Job names no project, so a filter hides it).
function paintList() {
  const filter = boardRepoFilter();
  const groups = view && listOpen ? NIGHT_GROUPS.map(function (g) {
    return [g[0], g[1], nightRows(view.digest, g[0]).filter(function (row) {
      return matchesRepoFilter(row, filter);
    })];
  }).filter(function (g) { return g[2].length; }) : [];
  // On the wide grid an empty lane is a strip; with these under it, it is not.
  if (groups.length) els.boardColDone.classList.remove('is-empty');
  const sig = JSON.stringify(groups);
  if (sig === listSig) return;
  listSig = sig;
  nightHost.replaceChildren.apply(nightHost, groups.map(function (g) { return entryGroup(g[0], g[1], g[2]); }));
}

// Called by every renderBoard().
export function renderDigest(body, liveRead) {
  view = digestView(body, liveRead);
  if (!view) listOpen = false;
  // Nothing to build until there is a card to show.
  const root = view ? builtCard() : document.getElementById('boardDigest');
  if (!root) return;
  root.hidden = !view;
  if (view) {
    paintCounts(root, view.counts);
    paintWaiting(root);
  }
  if (nightHost) paintList();
}

// --------------------------------------------------------------- taps

// The list a count belongs to, unfolded and scrolled to.
function showList(kind) {
  clearBoardRepoFilter();
  const night = NIGHT_GROUPS.some(function (g) { return g[0] === kind; });
  if (night) listOpen = true;
  renderBoard();
  const lane = kind === 'pipelines' ? els.boardColOther : els.boardColClaude;
  const section = night ? els.boardColDone : lane;
  section.open = true;
  const inside = night ? nightHost.querySelector('[data-kind="' + kind + '"]')
    : (kind === 'pipelines' ? section.querySelector('.board-item-ci') : null);
  (inside || section).scrollIntoView({ block: 'nearest' });
}

function openAnswers() {
  const target = view && view.answer;
  if (!target) return;
  const plan = view.plan;
  const run = view.run;
  clearBoardRepoFilter();
  renderBoard();
  if (target.questions) openChiefAnswers(plan, run, target.questions, target.questions[0]);
  else openOwnerAnswersAt(target.ref, target.group);
}

// Hidden at once; a stamp that did not land brings it back and says so. Also
// called by a submitted answer sheet, which reads the card when one is offered.
export async function markDigestRead() {
  const digest = state.board && state.board.digest;
  if (!digest || !digest.show || digest.morning === readMorning) return;
  readMorning = digest.morning;
  renderBoard();
  try {
    await jsonApi('/api/board/digest/read', { method: 'POST' });
  } catch (exc) {
    readMorning = null;
    renderBoard();
    apiFailToast('Could not dismiss the overnight card', exc);
  }
}
