/* Team OS tab: skill rows + one-tap launch, the running skill sessions, the
 * weekly recap glance row and the read-only content browser
 * (team-os/team-os-content.js).
 *
 * The Life tab's shape in the full app, cut to what team-os offers. A row's
 * tap launches a GitHub Copilot CLI session in the engine folder that
 * auto-invokes the bare /<skill> slash-command; pinned skills lead, then the
 * most recently launched, and a skill with a live session shows a green
 * badge; the Running card lists those sessions for a one-tap reopen. The skill
 * filter and the model pill share one line at the top of the Skills card. The
 * pill's menu lists Default ("" — Copilot picks) plus the config's Copilot
 * models, then the Detached and Resume switches Code › Projects also mounts
 * (launch-toolbar.js).
 */

import { els, state } from '../state.js';
import { renderHomeHead } from '../shell/home-head.js';
import { apiFailToast, logPollFailure, jsonApi } from '../api.js';
import { applyLaunchSizePayload } from '../shared/launch-size.js';
import { handleLaunchResponse } from '../shell/lazy-views.js';
import { SensitiveOutcome, runSensitiveAction } from '../shared/sensitive-action.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { wireModelCombo } from '../shared/model-combo.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { avatar, chip, sessionStatusParts } from '../widgets/glance.js';
import { fmtDuration } from '../shared/format.js';
import { dirKey, isTeamOsSession, openSession, teamOsSessionTitle } from '../sessions/sessions.js';
import { failedFetchState, setAsyncState } from '../widgets/async-state.js';
import { mountLaunchToolbar } from '../sessions/launch-toolbar.js';
import { listFilter } from '../widgets/list-filter.js';
import { openSettingsAt } from '../tabs.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { openBrowser, wireContentBrowser } from './team-os-content.js';
import { openHistory } from './team-os-history.js';
import { promptDialog } from '../widgets/confirm-dialog.js';

// The skill rows' kebab menu, on the vendored row-menu.
const skillMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

// The Skills card's launch switches: the shared toolbar Code › Projects
// mounts. The model combo beside it is the pane's own markup.
const teamLaunch = mountLaunchToolbar(document.getElementById('teamOsLaunchToolbar'), {
  ids: { detached: 'teamOsDetached', resume: 'teamOsResume' },
  detachedTitle: 'Launch detached: a console window on the PC, listed and killable in the Coding tab but no phone terminal',
  resumeTitle: 'Resume: reopen Copilot’s session picker (drops the skill prompt), in a phone terminal, or in the detached console when Detached is also on',
});

function launchDetached() { return !!(teamLaunch && teamLaunch.isDetached()); }
function launchResume() { return !!(teamLaunch && teamLaunch.isResume()); }

// The switches sit in the model menu, so the closed pill names any that is on
// (team-os.css draws `data-note` after the model's name).
function nameSwitches() {
  const names = [];
  if (launchDetached()) names.push('Detached');
  if (launchResume()) names.push('Resume');
  const trigger = document.getElementById('teamOsModelBtn');
  if (names.length) trigger.dataset.note = names.join(' · ');
  else delete trigger.dataset.note;
}

// The Skills list's name filter (the Apps filter's twin), re-applied
// after every render.
const skillsFilter = listFilter({
  input: els.teamOsFilterInput,
  list: els.teamOsList,
  empty: els.teamOsFilterEmpty,
  storageKey: 'app-launcher.filter.team-skills',
});

// The launch-model dropdown controller ({setValue, getValue, setOptions}).
// Read at launch time; no server round-trip — it's per-launch.
let teamOsModelCombo = null;

// '' is Default: let Copilot pick its own model.
function teamOsModel() {
  return (teamOsModelCombo && teamOsModelCombo.getValue()) || '';
}

// Default plus the config's Copilot models, rebuilt whenever the config
// lands (settings/claude-options.js calls it on every config read).
export function setTeamOsModelOptions() {
  if (!teamOsModelCombo) return;
  const models = ((state.config || {}).copilot || {}).models_available || [];
  const current = teamOsModel();
  teamOsModelCombo.setOptions([{ value: '', label: 'Default' }].concat(
    models.map(function (m) { return { value: m, label: m }; })
  ));
  teamOsModelCombo.setValue(models.indexOf(current) !== -1 ? current : '');
}

// ----------------------------------------------------------- skills list
// When the skills last read well: a failure before it is the
// list's error with Retry, one after it a stale line over the last list.
let skillsReadAt = 0;

function retrySkills() {
  fetchSkills().catch(function () {});
}

export async function fetchSkills() {
  if (!skillsReadAt) setAsyncState(els.teamOsState, 'loading', { message: 'Reading skills…' });
  try {
    const body = await jsonApi('/api/team-os/skills');
    skillsReadAt = Date.now();
    setAsyncState(els.teamOsState, 'ready');
    // One group per skill source. A server that predates sources sends the
    // flat list alone, which reads as the one group it always was.
    state.teamOsGroups = (body.groups || [{ source: '', label: '', cwd: '', skills: body.skills || [] }])
      .map(function (g) {
        return Object.assign({}, g, {
          skills: (g.skills || []).map(function (skill) {
            return Object.assign({}, skill, { source: g.source || '', sourceLabel: g.label || '' });
          }),
        });
      });
    state.teamOsSkills = state.teamOsGroups.reduce(function (all, g) { return all.concat(g.skills); }, []);
    renderSkills();
  } catch (exc) {
    logPollFailure('team-os skills fetch failed', exc);
    failedFetchState(els.teamOsState, !!skillsReadAt, skillsReadAt, 'the skills', retrySkills);
  }
}

// The avatar's glyph: the name's first letter, with the green running badge
// while the skill has a live session (the Running card lists them).
function skillAvatar(s, running) {
  const glyph = document.createElement('span');
  glyph.className = 'teamos-monogram';
  glyph.setAttribute('aria-hidden', 'true');
  glyph.textContent = String(s.name || s.id || '?').charAt(0).toUpperCase();
  return avatar(glyph, running ? 'alive' : 'none', 'teamos-avatar');
}

// "launched 3h ago", or nothing for a skill this app never started.
function launchedText(s) {
  const ago = fmtDuration(s.last_launched, { fromEpoch: true });
  if (!ago) return '';
  return ago === 'now' ? 'launched just now' : 'launched ' + ago + ' ago';
}

// Pinned skills first, then the most recently launched, then A to Z.
function bySkillOrder(a, b) {
  if (!!a.is_favorite !== !!b.is_favorite) return a.is_favorite ? -1 : 1;
  const al = a.last_launched || 0;
  const bl = b.last_launched || 0;
  if (al !== bl) return bl - al;
  return String(a.name).localeCompare(String(b.name));
}

// Pin or unpin: saved server-side, then the list is read again so the order
// comes from the saved list, not a local guess.
async function togglePin(s) {
  try {
    await jsonApi('/api/team-os/favorites', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: s.key || s.id, favorite: !s.is_favorite }),
    });
    await fetchSkills();
  } catch (exc) {
    apiFailToast('Could not update the pin', exc);
  }
}

// The live Team OS sessions; every skill's mark and the Running card read this one list.
function runningSessions() {
  return state.sessions.filter(function (s) { return s.alive !== false && isTeamOsSession(s); });
}

// Resume last is offered once this app has launched the skill; a conversation
// Copilot no longer keeps (or one that could not be checked) leaves it greyed
// with the reason, never a blank session.
const RESUME_LAST_WHY = {
  gone: 'The last conversation is no longer on this PC',
  unknown: 'Could not check whether the last conversation is still on this PC',
};

function skillMenuItems(s) {
  return [
    {
      dataset: { item: 'teamos-resume-last-btn' }, glyph: 'rotate-ccw',
      label: 'Resume last conversation',
      ariaLabel: 'Resume the last conversation of ' + s.name,
      hidden: !s.last_session || s.last_session === 'none',
      disabled: s.last_session !== 'resumable',
      hint: RESUME_LAST_WHY[s.last_session] || '',
      onTap: function () { launchSkill(s, { last: true }); },
    },
    {
      dataset: { item: 'teamos-start-new-btn' }, glyph: 'circle-plus',
      label: 'Start new session',
      ariaLabel: 'Start a new session with ' + s.name,
      onTap: function () { launchSkill(s, { picker: false }); },
    },
    {
      dataset: { item: 'teamos-start-args-btn' }, glyph: 'terminal',
      label: 'Start with arguments…',
      ariaLabel: 'Start ' + s.name + ' with arguments',
      onTap: function () { askForArgs(s, function (args) { launchSkill(s, { picker: false, args: args }); }); },
    },
    {
      dataset: { item: 'teamos-pick-session-btn' }, glyph: 'clipboard-list',
      label: 'Pick a session…',
      ariaLabel: 'Open Copilot’s session picker for ' + s.name,
      onTap: function () { launchSkill(s, { picker: true }); },
    },
    {
      dataset: { item: 'teamos-pin-btn' }, glyph: 'star',
      label: s.is_favorite ? 'Unpin' : 'Pin to top',
      ariaLabel: (s.is_favorite ? 'Unpin ' : 'Pin to the top: ') + s.name,
      onTap: function () { togglePin(s); },
    },
    {
      dataset: { item: 'teamos-history-btn' }, glyph: 'clock',
      label: 'History', ariaLabel: 'Conversation history of ' + s.name,
      onTap: function () { openHistory(s, resumeConversation); },
    },
    {
      dataset: { item: 'teamos-browse-btn' }, glyph: 'book-open',
      label: 'Read', ariaLabel: 'Browse ' + s.name,
      onTap: function () { openBrowser(s); },
    },
  ];
}

// The fold of a source the owner closed, kept across the redraws a sessions poll causes.
const closedSources = new Set();

// One skill's row, with its pin, last-launched line and kebab. `running` is
// every live Team OS session; a skill is marked live by its name in its own
// source's working folder.
function skillRow(s, group, running) {
  const live = running.filter(function (x) {
    return x.name === s.name && (!group.cwd || dirKey(x.project_dir) === dirKey(group.cwd));
  });
  const row = actionRow({
    id: s.key || s.id,
    className: 'teamos-item',
    title: s.name,
    meta: s.description || '',
    avatar: skillAvatar(s, live.length > 0),
    favorite: { on: !!s.is_favorite, onToggle: function () { togglePin(s); } },
    label: 'Launch ' + s.name,
    onMain: function () { launchSkill(s); },
    kebabClass: 'teamos-menu-anchor',
    kebabLabel: 'Skill actions',
  });
  const star = row.li.querySelector('.action-row-fav');
  if (star) {
    star.title = s.is_favorite ? 'Unpin ' + s.name : 'Pin ' + s.name + ' to the top';
    star.setAttribute('aria-label', star.title);
  }
  if (s.is_favorite) row.li.dataset.pinned = 'true';
  // Its own line, so a phone never cuts the description to make room for it.
  // A conversation known to be gone is said on the row; one that could not be checked is only the menu's hint.
  const launched = [launchedText(s), s.last_session === 'gone' ? 'last conversation gone from this PC' : '']
    .filter(Boolean).join(' · ');
  if (launched) {
    const line = document.createElement('span');
    line.className = 'action-row-meta teamos-launched';
    line.textContent = launched;
    row.main.querySelector('.action-row-text').appendChild(line);
  }
  const menuEl = skillMenu.attach(s.key || s.id, row.kebab, skillMenuItems(s));
  if (menuEl) menuEl.dataset.surface = 'team.skill-menu';
  return row.li;
}

// A source's fold: its label and, once the filter has run, the rows that show.
function sourceFold(group) {
  const fold = document.createElement('details');
  fold.className = 'list-fold';
  fold.dataset.source = group.source;
  fold.open = !closedSources.has(group.source);
  fold.addEventListener('toggle', function () {
    // A filter opens a fold with a match, which is not the owner choosing to open it.
    if (!fold.open) closedSources.add(group.source);
    else if (!els.teamOsFilterInput.value.trim()) closedSources.delete(group.source);
  });
  const summary = document.createElement('summary');
  summary.dataset.track = 'team-os.fold-source';
  summary.append(group.label + ' ');
  const count = document.createElement('span');
  count.className = 'collapse-count';
  summary.appendChild(count);
  const list = document.createElement('ul');
  list.className = 'card-list action-rows';
  list.setAttribute('aria-label', group.label + ' skills');
  fold.append(summary, list);
  return { fold: fold, list: list };
}

export function renderSkills() {
  const host = els.teamOsList;
  if (!host) return;
  renderHomeHead();
  const rows = document.createDocumentFragment();
  const running = runningSessions();
  const groups = state.teamOsGroups || [];
  // One source reads as the plain list it always was; two or more each get a fold.
  const folded = groups.length > 1;
  groups.forEach(function (group) {
    const skills = group.skills.slice().sort(bySkillOrder);
    let into = rows;
    if (folded) {
      const section = sourceFold(group);
      rows.appendChild(section.fold);
      into = section.list;
      if (!skills.length) {
        const none = document.createElement('li');
        none.className = 'muted small teamos-source-empty';
        none.textContent = group.available === false
          ? 'No skills folder found for ' + group.label + '.'
          : 'No skills found in ' + group.label + '.';
        into.appendChild(none);
      }
    }
    skills.forEach(function (s) { into.appendChild(skillRow(s, group, running)); });
  });
  host.replaceChildren(rows);
  // "No skills found" only after a good read: before one, an empty list is
  // teamOsState's loading or error, not an empty folder.
  els.teamOsEmpty.hidden = state.teamOsSkills.length !== 0 || !skillsReadAt;
  // An open menu whose row is gone drops its state; a reopened one keeps it.
  skillMenu.endRender();
  skillsFilter.apply();
  renderRunningCard(running);
}

// ------------------------------------------------- running sessions
// One row per live Team OS session, titled with its skill and the first words
// of the request, one tap to reopen it (the Coding tab's Running list opens
// the same overlay). The card is hidden while none is up.
function renderRunningCard(running) {
  const host = els.teamOsRunning;
  const list = els.teamOsRunningList;
  if (!host || !list) return;
  host.hidden = running.length === 0;
  const rows = running.map(function (s) {
    const title = teamOsSessionTitle(s);
    const status = sessionStatusParts(s.board_status, s.board_age_seconds);
    const row = actionRow({
      id: s.session_id,
      className: 'teamos-session-item',
      title: title,
      meta: status.status || 'running',
      tail: status.age,
      avatar: skillAvatar({ name: s.name }, true),
      label: 'Open ' + title,
      onMain: function () { openSession(s); },
    });
    return row.li;
  });
  list.replaceChildren.apply(list, rows);
}

// What a sessions poll redraws, kept so an unchanged poll touches no row.
let runningSig = '';

// Called after every sessions poll (lazy-views.js): only a changed set of
// sessions, titles or statuses redraws the list.
export function renderRunning() {
  const sig = runningSessions().map(function (s) {
    return [s.session_id, teamOsSessionTitle(s), s.board_status, s.board_column].join('|');
  }).join('\n');
  if (sig === runningSig) return;
  runningSig = sig;
  renderSkills();
}

// ------------------------------------------------- weekly recap
// One glance row under the skills: how long since the recap ledger
// last moved, a chip only for an exception (due or overdue, a draft ready),
// and ▶, which launches /weekly-recap (the interactive review) with the
// Skills toolbar's model and Detached switch.
export async function fetchRecapStatus() {
  try {
    state.teamOsRecap = await jsonApi('/api/team-os/recap-status');
    renderRecap();
  } catch (exc) {
    logPollFailure('team-os recap-status fetch failed', exc);
  }
}

// "last run 3 days ago", "last run today" or "never run".
function recapMeta(r) {
  if ((r.staleness || 'never') === 'never') return 'never run';
  const d = Math.round(r.age_days || 0);
  if (d <= 0) return 'last run today';
  return 'last run ' + d + (d === 1 ? ' day ago' : ' days ago');
}

function renderRecap() {
  const host = els.teamOsRecap;
  const list = els.teamOsRecapList;
  if (!host || !list) return;
  const r = state.teamOsRecap;
  // The header carries the recap's exception (home-head.js).
  renderHomeHead();
  if (!r || !r.available) {
    host.hidden = true;
    list.replaceChildren();
    return;
  }
  host.hidden = false;
  const status = r.staleness || 'never';
  const chips = [];
  if (status === 'due' || status === 'overdue') {
    chips.push(chip(status, 'attention', 'teamos-recap-chip'));
  }
  if (r.proposal_pending) chips.push(chip('draft ready', 'accent', 'teamos-recap-chip'));
  const row = actionRow({
    id: 'weekly-recap',
    className: 'teamos-recap-item',
    title: 'Weekly recap',
    tail: recapMeta(r),
    chips: chips,
    label: 'Review the weekly recap',
    onMain: launchRecap,
    avatar: avatar('notebook-text', 'none', 'teamos-recap-avatar'),
  });
  const verb = document.createElement('button');
  verb.dataset.track = 'team-os.recap-launch';
  verb.type = 'button';
  verb.id = 'teamOsRecapLaunch';
  verb.className = 'icon-button action-row-verb teamos-recap-launch';
  verb.innerHTML = icon('play');
  verb.title = 'Review the weekly recap (/weekly-recap)';
  verb.setAttribute('aria-label', 'Run weekly recap review');
  verb.addEventListener('click', launchRecap);
  row.li.appendChild(verb);
  list.replaceChildren(row.li);
}

// Toast suffix for the launch model: silent on Default, " (<id>)" otherwise.
function modelTag(model) {
  return model ? ' (' + model + ')' : '';
}

// One launch, the recap's or a skill's: passkey-gated like every spawn, so
// the terminal token rides along. A full-control session drops straight
// into the terminal; a detached one only appears in the Coding tab's list.
async function launch(spec) {
  const mode = launchDetached() ? 'remote' : 'pty';
  const payload = Object.assign({ mode: mode, model: teamOsModel() }, spec.body);
  // The phone carries its real terminal size so the PTY spawns at the
  // width the overlay will fit() to; a remote launch has no terminal.
  if (mode !== 'remote') applyLaunchSizePayload(payload);
  const verdict = await runSensitiveAction({
    key: spec.key,
    pending: spec.pending,
    icon: spec.icon,
    run: function () { return terminalJsonApi(spec.path, { method: 'POST', body: payload }); },
    done: function (result) {
      // A resume of a conversation a live session holds opens that session instead.
      if (result && result.already_open) {
        return result.session.kind === 'remote' ? 'Already running in a detached console' : 'Opened the running session';
      }
      return spec.done + (spec.picker ? '' : modelTag(payload.model)) + (mode === 'remote' ? ' (detached)' : '');
    },
    failPrefix: spec.failPrefix,
    unconfirmed: spec.unconfirmed,
  });
  if (verdict.outcome === SensitiveOutcome.DONE) {
    handleLaunchResponse(verdict.result.session);
    // The launch stamped the skill: read the list again so it moves up.
    fetchSkills().catch(function () {});
  } else if (spec.rereadOnFail) {
    // A refused resume means the row's state was stale: read it again so the row says so.
    fetchSkills().catch(function () {});
  }
  return verdict;
}

function launchRecap() {
  return launch({
    key: 'recap',
    path: '/api/team-os/recap/launch',
    body: {},
    pending: 'Launching weekly recap…',
    icon: 'sprout',
    done: 'Launched weekly recap',
    failPrefix: 'Recap launch failed',
    unconfirmed: 'Recap launch not confirmed — check the session list before trying again.',
  });
}

// The arguments a launch may carry after /<skill>: one line, up to 300
// characters, none a shell would read as syntax. The server is the authority
// (src/team_os/sources.py validate_args); this only saves a round trip.
const ARGS_MAX = 300;
const ARGS_BAD = /[&|;<>^%$`'"]/;

function argsProblem(text) {
  if (text.length > ARGS_MAX) return 'Arguments are at most ' + ARGS_MAX + ' characters.';
  const bad = text.match(ARGS_BAD);
  return bad ? 'Arguments cannot contain ' + bad[0] + ' (a shell would read it as syntax).' : '';
}

// The sheet that takes a skill's arguments, asked again with the same text
// while it holds one the server would refuse; `onArgs` gets the accepted line.
async function askForArgs(s, onArgs) {
  let text = '';
  let problem = '';
  for (;;) {
    const answer = await promptDialog({
      title: 'Start ' + s.name,
      message: problem || 'Added after /' + s.id + ', on one line. Leave empty to start it bare.',
      label: 'Arguments',
      placeholder: 'arguments',
      action: 'Start',
      tone: 'primary',
      value: text,
      typing: 'none',
    });
    if (answer === null) return;
    problem = argsProblem(answer);
    if (!problem) {
      onArgs(answer);
      return;
    }
    text = answer;
  }
}

// A row's tap follows the toolbar's Resume switch; the kebab's two launch
// items say which they want. Resume (the picker) drops the /<skill> prompt;
// `last` reopens the conversation of the skill's last launch.
export function launchSkill(s, opts) {
  const where = s.source ? '/api/team-os/sources/' + encodeURIComponent(s.source) + '/skills/' : '/api/team-os/skills/';
  if (opts && opts.last) {
    return launch({
      key: 'skill-launch:' + (s.key || s.id),
      path: where + encodeURIComponent(s.id) + '/launch',
      body: { resume_last: true },
      picker: true,
      pending: 'Reopening the last conversation of ' + s.name + '…',
      icon: 'rotate-ccw',
      done: 'Reopened the last conversation of ' + s.name,
      failPrefix: 'Could not resume',
      rereadOnFail: true,
      unconfirmed: 'Resume of ' + s.name + ' not confirmed — check the session list before trying again.',
    });
  }
  const picker = opts && typeof opts.picker === 'boolean' ? opts.picker : launchResume();
  const args = opts && opts.args ? opts.args : '';
  return launch({
    key: 'skill-launch:' + (s.key || s.id),
    path: where + encodeURIComponent(s.id) + '/launch',
    body: args ? { resume: picker, args: args } : { resume: picker },
    picker: picker,
    pending: (picker ? 'Opening the session picker for ' : 'Launching ') + s.name + '…',
    icon: picker ? 'clipboard-list' : 'sprout',
    done: picker ? 'Opening Copilot’s session picker for ' + s.name : 'Launched ' + s.name + (args ? ' with arguments' : ''),
    failPrefix: 'Launch failed',
    unconfirmed: 'Launch of ' + s.name + ' not confirmed — check the session list before trying again.',
  });
}

// One captured conversation reopened on its own Copilot session, with the
// toolbar's model and Detached switch; true once it is open, so the history
// sheet closes over it. The server reads the session id from the capture.
async function resumeConversation(s, c) {
  const verdict = await launch({
    key: 'team-os-history-resume:' + (s.key || s.id) + ':' + c.file,
    path: '/api/team-os/sources/' + encodeURIComponent(s.source) + '/skills/' + encodeURIComponent(s.id)
      + '/conversations/resume',
    body: { file: c.file },
    picker: true,
    pending: 'Reopening ' + c.title + '…',
    icon: 'rotate-ccw',
    done: 'Reopened ' + c.title,
    failPrefix: 'Could not resume',
    unconfirmed: 'Resume of ' + c.title + ' not confirmed — check the session list before trying again.',
  });
  return !!verdict && verdict.outcome === SensitiveOutcome.DONE;
}

// --------------------------------------------------------------- wire
export function wireTeamOs() {
  // No skills found: its fix is the Team OS folder.
  if (els.teamOsEmptyAction) {
    els.teamOsEmptyAction.addEventListener('click', function () {
      openSettingsAt('teamOsDir');
    });
  }
  wireContentBrowser();
  const host = document.getElementById('teamOsLaunchToolbar');
  // Before wireModelCombo: its menu handler stops a click from going further.
  host.addEventListener('click', nameSwitches);
  teamOsModelCombo = wireModelCombo(document.getElementById('teamOsModelCombo'));
  setTeamOsModelOptions();
  // Refresh skills + recap staleness the moment the tab opens (cheap: a live
  // directory scan + a single ledger stat).
  if (els.tabTeamOS) {
    els.tabTeamOS.addEventListener('click', function () {
      fetchSkills().catch(function () {});
      fetchRecapStatus().catch(function () {});
    });
  }
}
