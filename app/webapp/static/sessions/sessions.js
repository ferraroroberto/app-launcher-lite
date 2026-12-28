/* Running Claude Code sessions panel: list, stop, refresh.
 *
 * A row is one tap into the session overlay, plus a kebab (⋮) pinned right
 * and centred against the full row height, which opens the row's floating
 * action menu (Terminal · Chat · Rename · Stop).
 *
 * No disclosure chevron: in the kebab's place it would leave the row's
 * actions reachable only through the overlay.
 *
 * stopSession() below is still the one "Stop and kill" path,
 * same for both kinds, called from this menu, the overlay's ⋮ menu and the
 * Board drawer. The session-host types the agent's own quit command (Claude's /quit,
 * Copilot's /exit, …), waits briefly for a clean exit so shutdown hooks
 * run, then force-terminates as a fallback — and the window always closes.
 * Detached (remote) rows have no PTY to type into, so the host force-kills
 * the console directly. One exception to the no-confirm design: the fleet
 * chief — see stopSession()'s isChiefSession() guard.
 */

import { els, state } from '../state.js';
import {
  apiFailToast, isDesktopClient, jsonApi, logPollFailure, opensInPcWindow, sessionRoute, toast, writeClipboard,
} from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { renderHomeHead } from '../shell/home-head.js';
// The session overlay's two modes. Circular with this module by
// design (session-overlay.js → terminal.js / session-transcript.js → here
// for sessionTitle and the send helpers); nothing runs at import time.
import { closeSessionOverlay, openLinks, openSessionOverlay, renderTeamOsRunning } from '../shell/lazy-views.js';
import { canRestart, hasLinks, hasTranscriptReader, resolveSessionMode } from './session-modes.js';
import { revealInCard } from '../widgets/dom-utils.js';
import {
  CHIEF_KILL_CONFIRM, CHIEF_RESTART_CONFIRM, SESSION_RESTART_CONFIRM, isChiefSession, isOffBoard,
} from '../shared/session-kinds.js';
import { fmtCredits, fmtDuration } from '../shared/format.js';
import { SubmitState, submitState } from '../chat/submit-state.js';
import { SensitiveOutcome, runSensitiveAction } from '../shared/sensitive-action.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { attentionChip, chip, sessionRowBody, sessionStatusParts } from '../widgets/glance.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { icon } from '../_vendored/shell/icons/icons.js';
// The chief row's Start, Resume and Restart share the Board's lifecycle
// helper, which imports nothing of the Board, so the list stays drawable
// before the Board's code has loaded.
import { runChiefAction } from '../board/chief/chief-actions.js';
import { openSettingsAt } from '../tabs.js';
import { singleFlight } from '../shared/poll.js';

// Kept as a named re-export (apps.js, jobs.js, jobs-row.js, and this
// module's own row render all import it) over the shared formatter in
// format.js — same "3h 24m" elapsed-time granularity as before.
export function fmtAgo(epochSeconds) {
  return fmtDuration(epochSeconds, { fromEpoch: true, granular: true });
}

// Last path segment of a session's project dir — the project folder name
// the row's context line shows in place of the full path.
export function projectFolder(s) {
  const dir = String((s && s.project_dir) || '');
  const parts = dir.split(/[\\/]/).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : '';
}

// The folder name lowercased, used to spot a live title that merely echoes it.
function projectBasename(s) {
  return projectFolder(s).toLowerCase();
}

// Display title for a session, with smart precedence. The single source of truth both the Coding tab and the Board
// tab call, so a live session shows an identical title on both — do not
// re-derive a title in board.js or anywhere else.
//
//   0. ``manual_title`` — a launcher-native rename always wins.
//      It is the one title channel that works identically across every
//      agent (including detached sessions) without depending on agent-native
//      OSC support, so it overrides every auto-derived source below.
//   1. ``shared_name`` (joined agent-aware server-side into
//      every session dict as shared_name/shared_name_source) wins outright
//      when it's a real Claude-assigned title (name_source !== 'derived') —
//      the one cross-tab authoritative source: Claude's own /resume picker
//      title, kept fresh on every UserPromptSubmit/Stop hook fire.
//   2. else the OSC-parsed ``live_title`` — kept as a same-poll-cycle-faster
//      supplement: it updates sub-second inside an open terminal (parsed
//      straight off the PTY), while the shared source only refreshes on the
//      next hook fire + sessions-state.json poll. Only some agents self-name
//      per conversation this way: Claude emits a real summary, Codex emits
//      "<folder> | <model>", Pi emits "π - <folder>", Antigravity/Copilot
//      emit nothing — a short title that's just the folder name is a
//      project echo, no more distinctive than the launch name, so it's
//      skipped here in favor of prompt_title below.
//   3. else the first-prompt-derived title (prompt_title) — covers agents
//      that don't self-name, and de-genericizes the folder-only echoes.
//   4. else the shared name even when it's the generic derived
//      "<project>-N" fallback — still better than a bare project echo since
//      it distinguishes sibling sessions in the same directory.
//   5. else the folder-echo live title, then the launch name.
// Coding agents prefix their live title with a brand glyph (Claude's green ✳);
// the per-session agent icon already identifies the agent, so strip any
// leading run of non-alphanumeric characters.
export function sessionTitle(s) {
  const manual = String((s && s.manual_title) || '').trim();
  if (manual) return manual;
  const shared = String((s && s.shared_name) || '').trim();
  const sharedDerived = !!(s && s.shared_name_source === 'derived');
  const live = String((s && s.live_title) || '')
    .replace(/^[^\p{L}\p{N}]+/u, '')
    .trim();
  const prompt = String((s && s.prompt_title) || '').trim();
  const base = projectBasename(s);
  // A short live title containing the folder name is a project echo (Codex /
  // Pi), no more distinctive than the launch name. A real summary is longer
  // and not folder-dominated, so the word-count guard lets it through.
  const projectEcho = !!live && !!base &&
    live.toLowerCase().includes(base) && live.split(/\s+/).length <= 4;
  if (shared && !sharedDerived) return shared;
  if (live && !projectEcho) return live;
  // A Team OS skill's session leads with the skill, so two skills' first requests never read alike.
  if (prompt) return isTeamOsSession(s) ? teamOsSessionTitle(s) : prompt;
  if (shared) return shared;
  return live || (s && s.name) || (s && s.project) || 'session';
}

// A Team OS skill's session: started in a skill source's working folder under the skill's name.
export const dirKey = function (p) { return String(p || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase(); };
export function isTeamOsSession(s) {
  const config = state.config || {};
  // The sources Settings lists; a config that predates them has the Team OS folder alone.
  const dirs = (config.skill_sources || []).map(function (source) { return dirKey(source.cwd); });
  if (!dirs.length) dirs.push(dirKey(config.team_os_dir));
  const dir = dirKey(s && s.project_dir);
  return !!dir && dirs.indexOf(dir) !== -1;
}

// The skill, then the first words of the request typed into it; the bare skill until one is.
export function teamOsSessionTitle(s) {
  const name = String((s && s.name) || '').trim();
  const prompt = String((s && s.prompt_title) || '').trim();
  return !prompt || prompt.toLowerCase() === name.toLowerCase() ? name : name + ' — ' + prompt;
}

// ------------------------------------------------- row action menu
//
// One kebab per row opens a floating menu of the row's actions. The rail has
// no room for four separate icons on the phone without crowding the title,
// so they live behind one anchor. The menu machinery (open/close, outside
// tap, Escape, surviving the 4s poll re-render) is the vendored row-menu
// It floats left of the row's button column, top-aligned and
// overlapping it by 4px, so a long menu grows down over the rows below.
const sessionMenu = createRowMenu({
  className: 'session-menu',
  placement: {
    against: function (kebab) { return kebab.parentElement; },
    side: 'left', align: 'start', offset: -4,
  },
});

// The chief's kebab items beyond a session's own: Resume while it is
// stopped, Restart while it runs, and Chief settings, which opens
// Settings › Chief, either way. Resume reattaches the most recent chief
// conversation, falling back server-side to a fresh spawn when nothing is
// resumable; Restart is the same graceful stop-then-resume as the Board's.
// Resume's restart=true: if a chief came up meanwhile, it is still stopped
// and resumed, as on the Board.
function chiefMenuItems(kebab, alive) {
  return [
    {
      dataset: { item: 'chief-resume-btn' }, glyph: 'rotate-ccw',
      label: 'Resume', ariaLabel: 'Resume the chief',
      hidden: alive,
      onTap: function () {
        runChiefAction({
          button: kebab, label: 'Resume', resume: true, restart: true,
          onDone: fetchSessions.fresh,
        });
      },
    },
    {
      dataset: { item: 'chief-restart-btn' }, glyph: 'rotate-ccw',
      label: 'Restart', ariaLabel: 'Restart the chief',
      hidden: !alive,
      onTap: function () {
        runChiefAction({
          button: kebab, label: 'Restart', fresh: true, resume: true,
          onDone: fetchSessions.fresh, confirmMessage: CHIEF_RESTART_CONFIRM,
        });
      },
    },
    {
      dataset: { item: 'chief-settings-btn' }, glyph: 'sliders-horizontal',
      label: 'Chief settings',
      onTap: function () { openSettingsAt('chiefSheet'); },
    },
  ];
}

// The chief's row while no chief runs (replacing a separate
// "chief: not running" line): the crown avatar, and Start as the one plain
// icon-button verb on the row itself, through the same ensure endpoint as
// the Board's chat mode. Resume sits in the kebab: no glyph a reader knows
// names it.
function stoppedChiefRow() {
  const li = document.createElement('li');
  li.className = 'app-item chief-stopped-row session-item-chief';

  const main = document.createElement('div');
  main.className = 'app-main';
  const body = document.createElement('div');
  body.className = 'chief-stopped-body';
  sessionRowBody({
    agentId: 'copilot', agentLabel: 'GitHub Copilot CLI', badge: 'crown',
    title: 'Chief', meta: 'stopped', titleClass: 'name',
  }).forEach(function (node) { body.appendChild(node); });
  main.appendChild(body);
  li.appendChild(main);

  const actions = document.createElement('div');
  actions.className = 'row-actions session-actions';
  const start = document.createElement('button');
  start.dataset.track = 'sessions.chief-verb';
  start.type = 'button';
  start.id = 'codingChiefStart';
  start.className = 'icon-button action-row-verb chief-verb';
  start.innerHTML = icon('play');
  start.title = 'Start the fleet chief';
  start.setAttribute('aria-label', 'Start chief');
  start.addEventListener('click', function () {
    runChiefAction({ button: start, label: 'Start', onDone: fetchSessions.fresh });
  });
  actions.appendChild(start);
  const kebab = document.createElement('button');
  kebab.dataset.track = 'sessions.chief-menu';
  kebab.type = 'button';
  kebab.className = 'icon-button session-kebab';
  kebab.innerHTML = icon('ellipsis-vertical');
  kebab.title = 'Chief actions';
  kebab.setAttribute('aria-label', 'Chief actions');
  actions.appendChild(kebab);
  const menuEl = sessionMenu.attach('chief:stopped', kebab, chiefMenuItems(kebab, false));
  if (menuEl) menuEl.dataset.surface = 'code.chief-menu';
  li.appendChild(actions);
  return li;
}

// Like every polled list here, the new rows are built off the page and
// swapped in by one replaceChildren: the header fit reads layout, and a list
// that is empty at a layout read collapses the page, so the browser clamps the
// reader's scroll offset to the top.
export function renderSessions() {
  const host = els.sessionsList;
  const rows = document.createDocumentFragment();
  const shown = state.sessions;
  els.sessionsEmpty.hidden = shown.length !== 0;
  renderHomeHead();

  // The chief's row first, running or not: the standing
  // orchestrator is the one session that is always meant to be there.
  const chief = shown.find(isChiefSession);
  const ordered = chief
    ? [chief].concat(shown.filter(function (s) { return s !== chief; }))
    : shown;
  if (!chief) rows.appendChild(stoppedChiefRow());

  ordered.forEach(function (s) { rows.appendChild(sessionRow(s)); });
  host.replaceChildren(rows);
  // The open menu's row is gone (session ended) — drop the stale state.
  sessionMenu.endRender();
}

// One Running-sessions row: the open button, then its kebab rail.
function sessionRow(s) {
  const li = document.createElement('li');
  li.className = 'app-item session-item';
  // The crown avatar marks the chief; the class is the hook.
  const isChief = isChiefSession(s);
  if (isChief) li.classList.add('session-item-chief');
  // Stable hook so a test (or any consumer) can target a specific
  // session's row by id rather than position — e.g. the kill regression
  // must act on the session it launched, never ".first".
  li.dataset.sessionId = s.session_id;
  // The session in the wide layout's docked view.
  if (state.sessionView && state.sessionView.session.session_id === s.session_id) {
    li.setAttribute('aria-current', 'true');
  }

  const main = document.createElement('div');
  main.className = 'app-main';

  const remote = s.kind === 'remote';
  main.appendChild(sessionOpenButton(s, isChief, remote));
  li.appendChild(main);

  const actions = document.createElement('div');
  actions.className = 'row-actions session-actions';

  // One kebab, vertically centred against the full row height, opens the
  // row's floating action menu — a vertical icon + label list
  // It sits in its own rail *outside* the row button, so tapping
  // it opens the menu and never the session, while the row's own 60px tap
  // target still opens the session. The menu holds, in order:
  //   · Terminal — full-control rows only: the session overlay in
  //     Terminal mode (the PC mirror window instead, with that setting on
  //     for a desktop browser, as a row tap does).
  //   · Chat — every row whose agent has a transcript reader
  //     (Claude and Codex; hasTranscriptReader mirrors the
  //     endpoint's flavour map): the same overlay in Chat mode. The reader
  //     uses the agent's native history, never the PTY capture a detached
  //     row lacks.
  //   · Background tasks — Claude rows: the sheet of what the session launched
  //     with run_in_background or Monitor (running and finished).
  //   · Open in new window — full-control rows on a desktop browser only:
  //     the PC Edge window, whatever the "Open sessions in a new window"
  //     setting says.
  //   · Copy path — the full project path the row's context
  //     line now shortens to its folder name; the toast shows it on a phone.
  //   · Rename — a launcher-native override that always wins
  //     in sessionTitle()'s precedence, for both kinds. Submitting a blank
  //     title clears it, reverting to the automatic precedence.
  //   · Copy link — the overlay menu's own action (copySessionLink), for
  //     both kinds.
  //   · Stop-and-kill, both kinds: the session-host quits
  //     gracefully then force-falls-back; the window always closes. Keeps
  //     the `action-stop-close` hook (data-item; danger text, a danger
  //     tint on press).
  // The glyph is the kebab the Coding tile's project menu already uses;
  // the contents are the gear's, unchanged (second attempt).
  const kebab = document.createElement('button');
  kebab.dataset.track = 'sessions.menu';
  kebab.type = 'button';
  kebab.className = 'icon-button session-kebab';
  kebab.innerHTML = icon('ellipsis-vertical');
  kebab.title = 'Session actions';
  kebab.setAttribute('aria-label', 'Session actions');
  const items = sessionMenuItems(s, kebab, isChief, remote);
  actions.appendChild(kebab);
  const menuEl = sessionMenu.attach(s.session_id, kebab, items);
  if (menuEl) menuEl.dataset.surface = 'code.session-menu';

  li.appendChild(actions);

  return li;
}

// The row's one tap target: it opens the session overlay.
function sessionOpenButton(s, isChief, remote) {
  // Every row opens the session overlay in the mode it was last viewed in
  // a full-control row has a terminal, a detached row of an agent
  // with a transcript reader opens in Chat. A detached row of an agent
  // with *no* reader is tappable too — it opens Chat showing the reader's
  // own reason line. That shape is reachable today (`ssh` is registered in
  // SESSION_HOST_AGENTS and will never have a harness history), so no row
  // is inert and none is stranded. Kept deliberately from the first
  // attempt: restoring the kebab must not restore the dead row.
  const open = document.createElement('button');
  open.dataset.track = 'sessions.open';
  // The vendored action-row's main button, `session-open` the hook every row
  // test reads it through; `has-avatar` lays the avatar beside the text.
  open.className = 'action-row-main has-avatar session-open';
  open.type = 'button';

  // The shared session row: the agent's mark in an avatar whose
  // badge says it is alive (the chief's says crown), a one-line title, and
  // one meta line, "folder · status · age", then "up uptime". Chips only for exceptions: a detached
  // row says so; a full-control row is the normal case and says nothing.
  // The agent resolves against the registry (state.agents) so a new
  // agent's mark flows through untouched, falling back to Copilot.
  const known = state.agents.find(function (a) { return a.id === s.agent; });
  const chips = [];
  // What the Board says it needs from you: "needs you" or
  // "stalled", from the Board's own routing on this poll. No chip when
  // the placement is unknown.
  // The chief is out of the Board's lanes, so its row never claims it needs you.
  const attention = isOffBoard(s) ? null : attentionChip(s);
  if (attention) chips.push(attention);
  if (remote) chips.push(chip('detached', 'neutral', 'session-detached'));
  const ago = fmtAgo(s.started_at);
  // The Board's own "status · age", from this poll's Board
  // placement: the same formatter and words as the Board's row. The word
  // is dropped where the attention chip already says it; the age
  // stays. No placement (null) shows neither.
  const status = sessionStatusParts(s.board_status, s.board_age_seconds, {
    chief: isChief,
    hideStatus: !!attention,
  });
  // The folder name, not the full Windows path that wrapped to four lines
  // on a phone. The full path is the row's hover hint and the
  // row menu's Copy path.
  const body = sessionRowBody({
    agentId: known ? known.id : 'copilot',
    agentLabel: known ? known.label : 'GitHub Copilot CLI',
    badge: isChief ? 'crown' : (s.alive === false ? 'down' : 'alive'),
    title: sessionTitle(s),
    // The model follows the folder; `model` is the transcript's live answer
    // over the launch flag (src/session_model.py), absent when unknown.
    metaHead: projectFolder(s),
    metaModel: s.model || '',
    meta: status.status,
    // A Copilot session's AI credits sit by the age; no figure, no tail.
    metaTail: [status.age, s.ai_credits != null ? fmtCredits(s.ai_credits) + ' AIC' : '', ago ? 'up ' + ago : ''],
    chips: chips,
    // `.name`: the hook every row test reads the title through.
    titleClass: 'name',
  });
  body.forEach(function (node) { open.appendChild(node); });
  open.dataset.kind = remote ? 'remote' : 'pty';
  if (s.project_dir) open.title = s.project_dir;
  open.addEventListener('click', function () { openSession(s); });
  return open;
}

// This launcher's own address for one session.
export function sessionDeepLink(sid) {
  return location.origin + location.pathname + '?session=' + encodeURIComponent(sid);
}

// What Copy link writes, and how to describe it. The server resolves the
// provider's own session URL per agent as `web_url` (Claude's captured
// remote-control link, Copilot's web view of its task): it keeps working
// without this launcher, so it is copied when there is one. The launcher's
// ?session= link is the fallback (main.js boot reads it; unlike ?terminal= it
// never claims PC-mirror ownership), and the toast says which one went to the
// clipboard, so a downgrade is never silent. The bare {session_id, name} a
// ?session= deep link opens with carries no web_url: until the list has its
// row it lands on the fallback.
export const PROVIDER_NAMES = { claude: 'Claude', copilot: 'Copilot' };

function sessionCopyLink(s) {
  if (s.web_url) {
    return { url: s.web_url, message: (PROVIDER_NAMES[s.agent] || 'Provider') + ' web link copied' };
  }
  return {
    url: sessionDeepLink(s.session_id),
    message: 'Launcher link copied: works only while the launcher runs, on the tailnet',
  };
}

// The sessions list's own row for a session; undefined while it has none.
export function listedRow(sid) {
  return state.sessions.find(function (x) { return x.session_id === sid; });
}

// The one Copy link action, for the list row's menu and the overlay's.
// The list's row wins over `s`, which may be older than the last poll.
// iOS only allows a clipboard write inside the tap gesture: call it
// synchronously from the click handler.
export function copySessionLink(s) {
  const link = sessionCopyLink(listedRow(s.session_id) || s);
  writeClipboard(link.url).then(
    function () { toast(link.message, 'good', { icon: 'link' }); },
    function (exc) { apiFailToast('Copy link failed', exc); }
  );
}

// The row menu's items, in order, Stop last.
function sessionMenuItems(s, kebab, isChief, remote) {
  const items = [
    {
      dataset: { item: 'session-terminal-btn' }, glyph: 'terminal',
      label: 'Terminal', ariaLabel: 'Open terminal',
      hidden: remote,
      onTap: function () { openSession(s, 'terminal'); },
    },
    {
      dataset: { item: 'session-chat-btn' }, glyph: 'messages-square',
      label: 'Chat', ariaLabel: 'Open chat',
      hidden: !hasTranscriptReader(s),
      onTap: function () { openSession(s, 'chat'); },
    },
    {
      dataset: { item: 'session-links-btn' }, glyph: 'link',
      label: 'Links', ariaLabel: 'Show links',
      hidden: !hasLinks(s),
      onTap: function () { openLinks(s); },
    },
    {
      dataset: { item: 'session-open-window-btn' }, glyph: 'monitor',
      label: 'Open in new window', ariaLabel: 'Open in a new window',
      hidden: remote || !isDesktopClient(),
      onTap: function () { openWindowFromMenu(s); },
    },
    {
      dataset: { item: 'session-copy-path-btn' }, glyph: 'copy',
      label: 'Copy path', ariaLabel: 'Copy the project path',
      hidden: !s.project_dir,
      onTap: function () { copyProjectPath(s.project_dir); },
    },
    {
      glyph: 'pencil', label: 'Rename', ariaLabel: 'Rename session',
      onTap: function () { openSessionRename(s); },
    },
    {
      dataset: { item: 'session-copy-link-btn', track: 'sessions.copy-link' },
      glyph: 'link', label: 'Copy link', ariaLabel: 'Copy session link',
      onTap: function () { copySessionLink(s); },
    },
  ];
  items.push({
    dataset: { item: 'session-restart-btn', track: 'sessions.restart' }, glyph: 'rotate-ccw',
    label: 'Restart', ariaLabel: 'Restart session on the same conversation',
    hidden: !canRestart(s),
    onTap: function () { restartSession(s); },
  });
  // The chief's own controls sit before Stop, which stays last.
  if (isChief) Array.prototype.push.apply(items, chiefMenuItems(kebab, s.alive !== false));
  items.push({
    dataset: { item: 'action-stop-close' }, glyph: 'x', danger: true,
    label: 'Stop', ariaLabel: 'Stop and kill session',
    onTap: function () { stopSession(s); },
  });
  return items;
}

// The row menu's Open in new window. With the server's window mirroring
// off there is no window to open, so the item says so instead of silently
// doing nothing.
async function openWindowFromMenu(s) {
  if (!(await openPcWindow(s))) {
    toast('Window mirroring is off in the server config', 'error');
  }
}

// The row menu's Copy path: the toast names the path, so a phone (with no
// hover) still sees the full path the row's context line now leaves out.
async function copyProjectPath(path) {
  try {
    await writeClipboard(path);
    toast('Copied ' + path, 'good');
  } catch (exc) {
    apiFailToast('Could not copy the path', exc);
  }
}

// Open (or focus) the session's PC Edge --app window through the mirror
// route. Resolves true when a window is now showing it; false when the server
// has window mirroring disabled, so the caller can fall back to the page. A
// request failure toasts and resolves true: the caller must not then open a
// second view on top of the error.
async function openPcWindow(s) {
  try {
    const r = await jsonApi(
      sessionRoute(s.session_id, '/mirror'),
      { method: 'POST' }
    );
    if (!(r && r.mirrored)) return false;
    toast(
      (r.action === 'focused' ? 'Focused ' : 'Opened ') +
        sessionTitle(s) + ' window',
      'good',
      { icon: 'monitor' }
    );
  } catch (exc) {
    apiFailToast('Open window failed', exc);
  }
  return true;
}

// Open a session when its row (or its kebab's Terminal / Chat item) is
// tapped — the Board drawer's Chat / Terminal button calls this too.
// `mode` forces 'terminal' or 'chat'; without it the session opens
// in the mode it was last viewed in (session-overlay.js), a detached
// session always in Chat, and a first open in Chat unless Settings says
// Terminal. Everything renders in the page. The one exception is the
// "Open sessions in a new window" setting (off by default) on a desktop
// browser: a full-control session's terminal then opens in a dedicated PC
// Edge --app window — the same window a new-session launch opens — so it can
// be closed without fear while the session keeps running headless. A second
// tap focuses that window rather than spawning a duplicate. The kebab's "Open in new
// window" reaches the same window with the setting off.
export async function openSession(s, mode) {
  const resolved = resolveSessionMode(s, mode);
  if (opensInPcWindow() && s.kind !== 'remote' && resolved === 'terminal') {
    // Mirroring disabled server-side falls through to the in-page terminal.
    if (await openPcWindow(s)) return;
  }
  openSessionOverlay(s, resolved);
}

// Resolves true only once the host took the stop.
export async function stopSession(s) {
  // No confirm — one tap stops. The stop is graceful
  // (the agent's own quit, then force-fallback) and a mis-tap is resumable,
  // so a confirmation dialog is just friction. The one exception is the
  // fleet chief (parity with the Board tab's own drawer guard, the
  // isChiefCard() check on the drawer's stop button in board.js::buildDrawer):
  // the chief is the one session a mis-tap shouldn't take down, from either
  // the Coding tab's row or the terminal overlay's kill button (which calls
  // this same function). The Board drawer's own call passes a stripped
  // {session_id, name} object with no kind/label, so isChiefSession() is a
  // safe no-op there and it never double-confirms.
  if (isChiefSession(s) && !(await confirmDialog(CHIEF_KILL_CONFIRM))) return false;
  const verdict = await runSensitiveAction({
    key: 'stop:' + s.session_id,
    pending: 'Stopping ' + s.name + '…',
    icon: 'octagon-x',
    run: function () {
      return jsonApi(
        sessionRoute(s.session_id, '/stop'),
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ mode: 'quit' }),
        }
      );
    },
    done: function () { return 'Stop sent to ' + s.name; },
    failPrefix: 'Stop failed',
    unconfirmed: 'Stop of ' + s.name + ' not confirmed — check the session list before trying again.',
  });
  if (verdict.outcome !== SensitiveOutcome.DONE) return false;
  // The overlay showing this session closes whichever pane is up —
  // a detached session viewed in Chat has no state.terminal to key on.
  if (state.sessionView &&
      state.sessionView.session.session_id === s.session_id) {
    closeSessionOverlay();
  }
  setTimeout(fetchSessions.fresh, 1500);
  return true;
}

// Restart: stop the agent, then start it again on the conversation it holds.
// The server answers with the new session's id (the old process is gone), so
// an overlay showing the old one closes rather than hanging on a dead id. A
// cold spawn after a graceful stop outlasts the default timeout.
export async function restartSession(s) {
  if (!(await confirmDialog(SESSION_RESTART_CONFIRM))) return;
  const verdict = await runSensitiveAction({
    key: 'restart:' + s.session_id,
    pending: 'Restarting ' + s.name + '…',
    icon: 'rotate-ccw',
    timeoutMs: 60000,
    run: function () {
      return terminalJsonApi(sessionRoute(s.session_id, '/restart'), { method: 'POST', body: {} });
    },
    done: function () { return s.name + ' restarted on the same conversation'; },
    failPrefix: 'Restart failed',
    unconfirmed: 'Restart of ' + s.name + ' not confirmed — check the session list before trying again.',
  });
  if (verdict.outcome === SensitiveOutcome.DROPPED) return;
  if (verdict.outcome === SensitiveOutcome.DONE &&
      state.sessionView && state.sessionView.session.session_id === s.session_id) {
    closeSessionOverlay();
  }
  fetchSessions.fresh();
}

// One session-list read in flight per page: the poll, a visit and an open share it.
export const fetchSessions = singleFlight(readSessions);

// Resolves true only when the list was read, false when it is stale.
async function readSessions() {
  try {
    const body = await jsonApi('/api/claude-code/sessions');
    state.sessions = body.sessions || [];
    // Unknown (null) unless the server said a number: never read as zero.
    state.chiefQuestions = typeof body.chief_questions === 'number' ? body.chief_questions : null;
    state.ownerChecks = typeof body.owner_checks === 'number' ? body.owner_checks : null;
    renderSessions();
    renderTeamOsRunning();
    return true;
  } catch (exc) {
    // Sessions polling is best-effort — don't spam toasts.
    logPollFailure('sessions fetch failed', exc);
    return false;
  }
}

// --------------------------------------------------- rename dialog
//
// One dialog shared by the Coding tab's row rename button and the Board
// tab's drawer rename button (board.js imports openSessionRename), the same
// way #renameDialog is shared across the Apps tab's rename affordances.
// ``onDone`` lets a caller optimistically patch its own view of the session
// instead of always re-fetching (the Board drawer stays open across a
// rename, and patching shows the new title without waiting on a poll).
let renameSessionTarget = null;
let renameSessionOnDone = null;

export function openSessionRename(s, onDone) {
  renameSessionTarget = s;
  renameSessionOnDone = onDone || null;
  els.sessionRenameInput.value = sessionTitle(s);
  els.sessionRenameDialog.showModal();
}

// Send from a session's Chat mode. The chat pane's
// composer and the Board drawer's post to the same kind-agnostic /input
// route: a PTY session submits with the host's framing, settle
// and ingest verification; a detached session is typed into
// its PC console by PID and can only ever answer ``delivered: "unconfirmed"``.
// The row's old Send message dialog is gone — the composer covers
// both kinds — so the gate, the request and the outcome wording live here
// once. The row menu that used to open that dialog still exists (it is the
// kebab's menu), but it no longer carries a Send item.

// A detached session whose agent the registry says was never probed for
// console input (``console_input: false`` from /api/agents). Only an explicit
// false refuses: the boot fallback list carries no flag until that fetch
// lands, and "not known yet" must not grey Send out for the whole open — the
// session-host still refuses an unprobed agent with a 502 console_failed.
export function detachedSendRefused(s) {
  if (!s || s.kind !== 'remote') return false;
  const known = (state.agents || []).find(function (a) { return a.id === s.agent; });
  return !!known && known.console_input === false;
}

// /input is passkey-gated (middleware `_TERMINAL_GUARD_RULES`), so the
// request carries the terminal token — without it a phone behind a configured
// passkey gate gets a 401, which api() turns into the sign-in sheet. Loopback
// and an unconfigured gate resolve '' and the header is simply left off.
export async function sendSessionMessage(sid, text) {
  return terminalJsonApi(
    sessionRoute(sid, '/input'),
    { method: 'POST', body: { data: text, submit: true }, timeToken: true }
  );
}

// The toast for one successful /input answer: `{ text, kind }`. Each verdict
// gets its own words, because folding them into "sent" is exactly what
// the delivery bugs came from. The failures never get here — a payload the
// terminal never echoed (502 not_ingested), a console that did not take the
// keystrokes (502 console_failed), an exited session (409) all throw, and
// the caller toasts them as "Send failed" with the text kept.
//
// `opts.watch`: the caller will look for evidence the agent took an
// unconfirmed send (Chat reads the transcript it already polls), so the
// verdict says "Sent" and carries `watch: true`; the warning is that look's to
// raise, as NOT_PICKED_UP. A caller that cannot look keeps the old wording,
// because "Sent" with nothing behind it would pass an unchecked send silently.
export const NOT_PICKED_UP = {
  text: 'Sent, but the agent hasn’t picked it up. Your text is back in the box',
  kind: 'error',
};

export function sendOutcome(verdict, opts) {
  const v = verdict || {};
  // Detached: a console has no output stream, so this is the best a
  // successful send can ever be — not a failure.
  if (v.delivered === 'unconfirmed') {
    return { text: 'Sent, not confirmed: typed into the PC console', kind: '' };
  }
  switch (submitState(v)) {
    case SubmitState.CONFIRMED:
      return { text: 'Sent', kind: 'good' };
    case SubmitState.UNCONFIRMED:
      // A short payload or a bare submit: Enter went in, nothing checked it.
      if (opts && opts.watch) return { text: 'Sent', kind: '', watch: true };
      return { text: 'Sent, not confirmed: nothing verified the agent took it', kind: '' };
    case SubmitState.PENDING:
      // 202: in the agent's composer, Enter still with the watcher.
      return { text: 'Queued: the agent is busy, Enter goes in once it settles', kind: '' };
    case SubmitState.NOT_SUBMITTED:
      // Enter withheld, or pressed twice with the paste still on the input line.
      return { text: 'Not submitted: the text is in the agent’s input line but Enter did not go through', kind: 'error' };
    default:
      break;
  }
  // An older session-host carries no submit_state; only an
  // explicit `delivered: true` reads as a landing.
  if (v.delivered === true) return { text: 'Sent', kind: 'good' };
  return { text: 'Sent, not confirmed', kind: '' };
}

function wireSessionRenameDialog() {
  els.sessionRenameCancel.addEventListener('click', function () {
    els.sessionRenameDialog.close();
  });
  els.sessionRenameForm.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    if (!renameSessionTarget) return;
    const title = els.sessionRenameInput.value.trim();
    try {
      await jsonApi(
        sessionRoute(renameSessionTarget.session_id, '/rename'),
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title }),
        }
      );
      els.sessionRenameDialog.close();
      if (renameSessionOnDone) {
        renameSessionOnDone(title);
      } else {
        await fetchSessions.fresh();
      }
    } catch (exc) {
      apiFailToast('Rename failed', exc);
    }
  });
}

export function wireSessions() {
  // No sessions yet: a session starts from a project.
  const sessionsEmptyAction = document.getElementById('sessionsEmptyAction');
  if (sessionsEmptyAction) {
    sessionsEmptyAction.addEventListener('click', function () {
      revealInCard(document.querySelector('details.projects-card'));
    });
  }
  wireSessionRenameDialog();
}
