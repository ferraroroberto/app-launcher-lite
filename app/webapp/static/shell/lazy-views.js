/* The views a tap opens load on that first tap, not with the page.
 *
 * The chat, terminal, changes, links, Screen and Progress code, the Jobs,
 * Team OS and Board tabs, the Code and Apps tabs' drawing on a boot that
 * reopens on the Board, the Settings pane and the shared composer are most
 * of the app's JavaScript, and none of it draws the shell or the session
 * list. A phone with an empty
 * cache (a first visit, or any visit after a deploy, since one hash stamps
 * every module URL) downloaded all of it before either could draw. Each
 * group below loads and wires its listeners once: on the first call that
 * needs it, or from prefetchViews() once the page has drawn, so a later
 * first open finds it already parsed. The groups download as a few view
 * bundles (bundles/*.js): the bundler makes one file per import() target, so
 * a target per module is a request per module on the phone's link. A new lazy
 * view joins a bundle rather than adding a target.
 *
 * Nothing in the first-load graph imports these modules statically; every
 * caller goes through the functions here.
 */

import { state } from '../state.js';
import { opensInPcWindow, toast } from '../api.js';
import { offerReload } from './stale-chunk.js';
import { fetchSessions } from '../sessions/sessions.js';
import { readApps } from '../apps/apps-reads.js';
import { wireUsageMenu } from '../progress/usage-menu.js';
import { resolveSessionMode, terminalAvailable } from '../sessions/session-modes.js';

// Settles when the page is visible: at once, or on its next return from the
// background. A hidden tab reads nothing from the API, and wiring a view can
// read it, so the background prefetch holds such a read until then.
function whenVisible() {
  if (!document.hidden) return Promise.resolve();
  return new Promise(function (resolve) {
    const onChange = function () {
      if (document.hidden) return;
      document.removeEventListener('visibilitychange', onChange);
      resolve();
    };
    document.addEventListener('visibilitychange', onChange);
  });
}

// A group loads once; a failed load (a dropped connection) is retried by
// the next call instead of staying failed.
function group(load, adoptWire) {
  let pending = null;
  let loaded = null;
  const get = function () {
    if (!pending) {
      pending = load().then(function (mods) {
        loaded = mods;
        return mods;
      }, function (exc) {
        pending = null;
        throw exc;
      });
    }
    return pending;
  };
  get.loaded = function () { return loaded; };
  // A module the caller already evaluated: wire it now, with no import()
  // hop, whose resolution waits behind the boot's other tasks.
  get.adopt = function (mod) {
    if (pending) return;
    loaded = adoptWire(mod);
    pending = Promise.resolve(loaded);
  };
  return get;
}

// The overlay holds the terminal and the chat pane, and both reach the
// changes overlay, the links sheet and the sub-agents sheet, and a Chat folder
// chip opens the folder view, so they wire together, in the order main.js wired them when
// they were part of the first load.
// The views of bundles/session-views.js; the composer kit below is its other half.
function loadSessionModules() {
  return import('../bundles/session-views.js').catch(offerReload);
}

const sessionViews = group(function () {
  return loadSessionModules().then(function (views) {
    views.terminal.wireTerminal();
    views.chat.wireChatPane();
    views.changes.wireChanges();
    views.links.wireLinks();
    views.subagents.wireSubagents();
    views.folder.wireFolderView();
    return views;
  });
});

const screenView = group(function () {
  return import('../bundles/tab-views.js').catch(offerReload).then(function (b) {
    const m = b.screen;
    m.wireScreenView();
    return m;
  });
});

// The Jobs tab loads on its first visit (or at boot when the app reopens on
// it); until then nothing reads or polls jobs. A search typed before it
// landed runs once it has.
const jobsTab = group(function () {
  return import('../bundles/tab-views.js').catch(offerReload).then(function (b) {
    const m = b.jobs;
    m.wireJobs();
    const search = document.getElementById('jobsSearchInput');
    if (search && search.value) search.dispatchEvent(new Event('input'));
    return m;
  });
});

// The Board tab loads on its first visit, or once the phone goes idle; a
// boot that reopens on it, or lands on a ?board= link, hands over the module
// main.js evaluated (adoptBoard). Text typed into its project filter before
// it landed is replayed, as Jobs' search is.
function wireBoardModule(m) {
  m.wireBoard();
  const repo = document.getElementById('boardDispatchRepoInput');
  if (repo && repo.value) repo.dispatchEvent(new Event('input'));
  return m;
}
const boardTab = group(function () {
  return import('../board/board.js').catch(offerReload).then(wireBoardModule);
}, wireBoardModule);

// The Code and Apps tabs' drawing: the project list, its toolbar and git
// sync, and the Apps, Trays, Running and Other ports cards. Any boot but a
// Board-first one hands over the modules main.js evaluated before its wiring
// (adoptApps); a Board-first boot loads them after the lanes draw, or on the
// first visit to either tab. The registry and agent reads the Board needs run without them
// (apps/apps-reads.js), and loading draws what those reads brought.
function wireAppsModules(m) {
  m.apps.wireApps();
  return m;
}
const appsView = group(function () {
  return Promise.all([
    import('../apps/apps.js'),
    import('../apps/apps-coding.js'),
    import('../apps/apps-listeners.js'),
  ]).catch(offerReload).then(function (m) {
    return wireAppsModules({ apps: m[0], coding: m[1], listeners: m[2] });
  });
}, wireAppsModules);

// The Board's answer sheet. The poll's last chief run state is replayed on
// load, so a sheet opened later gates Done on it as before.
let lastChiefRun;
const answerSheet = group(function () {
  return import('../bundles/board-views.js').catch(offerReload).then(function (b) {
    const m = b.answers;
    m.wireChiefAnswers();
    if (lastChiefRun !== undefined) m.syncChiefAnswers(lastChiefRun);
    return m;
  });
});

// A Board card's drill-down drawer loads with the first card opened, or once
// the phone goes idle, never with the Board: its lanes draw without it.
const boardDrawer = group(function () {
  return import('../bundles/board-views.js').catch(offerReload).then(function (b) { return b.drawer; });
});

// The note sheet a Chief's plan row opens.
const planNoteSheet = group(function () {
  return import('../bundles/board-views.js').catch(offerReload).then(function (b) { return b.planNote; });
});

// The Board's "Since you last looked" card: it draws after its own read, so
// its code loads with the Board's first read, not before the lanes draw.
const journalCard = group(function () {
  return import('../bundles/board-views.js').catch(offerReload).then(function (b) {
    const m = b.journal;
    m.wireJournal();
    return m;
  });
});

// The Apps tab's rename and scan dialogs: only a tap opens either.
const appsDialogs = group(function () {
  return import('../apps/apps-dialogs.js').catch(offerReload).then(function (m) {
    m.wireRenameDialog();
    m.wireScanDialog();
    return m;
  });
});

// The shared composer, its mic and the session upload path, for the Board
// drawer's reply box.
const composerKit = group(function () {
  return loadSessionModules().then(function (m) {
    return {
      mountComposer: m.composer.mountComposer,
      uploadSessionFile: m.compose.uploadSessionFile,
    };
  });
});

// The Settings pane's code: its sheets, fields and rows. The page loads on
// the Code or Board tab, and Settings opens from a header's gear, so none of
// it draws the first screen. Loaded, it draws the config the boot already
// read, and a load that lands during a Settings visit reads what a visit
// reads (the token count, the documents list, the data structure, the lid switch), whose own tab
// listeners were not yet attached when the visit began.
const settingsPane = group(function () {
  return import('../bundles/settings-views.js').catch(offerReload).then(function (m) {
    // Bound before the pane counts as loaded, so a held tap on the Password
    // row finds its listener. Binding reads the password state, so it waits
    // for a visible page.
    return whenVisible().then(function () {
      return m.security.wireSecurity(document.getElementById('securityPasswordRow'));
    }).then(function () { return m; });
  }).then(function (m) {
    const s = { sheets: m.sheets, performance: m.performance, lid: m.lid, speech: m.speech, network: m.network, mirror: m.mirrorBrowser, presets: m.presets, serving: m.serving, photos: m.photos, documents: m.documents };
    const fetchConfig = m.claudeOptions.fetchConfig;
    s.network.wireNetworkAccess(fetchConfig);
    s.presets.wireLaunchPresets(m.claudeOptions.savePresets);
    s.lid.wireLidKeepAwake();
    // Settings > Full screen on Edge: the row stays hidden in any other
    // browser. Same localStorage prefix as the theme and text size.
    m.fullscreen.bindFullscreen(document.getElementById('fullscreenRow'), 'app-launcher');
    m.installReadiness.renderInstallReadiness();
    m.diagnostics.wireDiagnostics();
    s.performance.wirePerformance();
    s.sheets.wireSettingsSheets();
    m.tokens.wireTokens();
    m.documents.wireDocuments();
    m.dataStructure.wireDataStructure();
    m.webPush.wireWebPush();
    // Settings > Text size: the pre-paint boot script reads the same key.
    const textSize = document.getElementById('textSizeControl');
    if (textSize) m.textSize.bindTextSize(textSize, 'app-launcher');
    if (state.config) {
      s.performance.renderPerformance(state.config);
      s.speech.renderSpeech(state.config);
      s.serving.renderServing(state.config);
      s.mirror.renderMirrorBrowser(state.config);
      s.photos.renderPhotoCompression(state.config);
      s.network.renderNetworkAccess(state.config);
      s.presets.renderLaunchPresetsEditor();
    }
    s.sheets.renderSettingsValues();
    if (state.tab === 'settings') {
      m.tokens.ensureLoaded();
      m.documents.fetchList(true);
      s.lid.loadLidKeepAwake();
      m.webPush.refreshWebPush();
    }
    return s;
  });
});

// The Team OS tab loads on its first visit, or once the phone goes idle; a
// boot that reopens on it loads it from the boot's skills read. A filter
// typed before it landed is replayed, as Jobs' search is.
const teamOsTab = group(function () {
  return import('../bundles/tab-views.js').catch(offerReload).then(function (b) {
    const m = b.teamOs;
    m.wireTeamOs();
    const filter = document.getElementById('teamOsFilterInput');
    if (filter && filter.value) filter.dispatchEvent(new Event('input'));
    return m;
  });
});

const progressSheet = group(function () {
  return import('../bundles/tab-views.js').catch(offerReload).then(function (b) {
    const m = b.progress;
    m.wireProgressSheet();
    return m;
  });
});

// Run `fn` on a group's modules. A loaded group runs it synchronously, still
// inside the tap that asked: a pop-up window or a passkey prompt needs
// that gesture, and an await in between can lose it.
function use(get, fn) {
  const ready = get.loaded();
  if (ready) return Promise.resolve(fn(ready));
  return get().then(fn, function (exc) {
    console.warn('lazy-views: a view failed to load', exc);
    if (exc && exc.reloadOffered) return;
    toast('Could not load this view. Check the connection and try again.', 'error');
  });
}

export function openTerminal(session) {
  startTerminalFor(session, 'terminal');
  return use(sessionViews, function (v) { return v.terminal.openTerminal(session); });
}

export function openSessionOverlay(session, wantMode) {
  startTerminalFor(session, wantMode);
  return use(sessionViews, function (v) { return v.overlay.openSessionOverlay(session, wantMode); });
}

// Nothing can be open before the session views have loaded.
export function closeSessionOverlay() {
  const views = sessionViews.loaded();
  if (views) views.overlay.closeSessionOverlay();
}

export function forgetSessionOrigin() {
  return use(sessionViews, function (v) { return v.overlay.forgetSessionOrigin(); });
}

export function openLinks(session) {
  return use(sessionViews, function (v) { return v.links.openLinks(session); });
}

export function openChanges(project, onDiscard) {
  return use(sessionViews, function (v) { return v.changes.openChanges(project, onDiscard); });
}

// The PC mirror window titles itself before its first network call. Calls
// queued on the same load run in order, so this lands before the deep
// link's openTerminal.
export function markMirrorWindowEarly(sid) {
  return use(sessionViews, function (v) { return v.mirror.markMirrorWindowEarly(sid); });
}

// The post-launch tail shared by every PTY-launch response handler (Coding
// tab's launchApp, Team OS's skill launch): refresh the sessions list, then
// drop straight into the in-page terminal for a full-control (non-'remote')
// session on a phone — a desktop browser already got its dedicated PC Edge
// window instead (the setting is on), so it stays on the SPA. No-op when
// the launch produced no session (a non-claude-code app launch).
export function handleLaunchResponse(session) {
  if (!session) return;
  fetchSessions().catch(function () {});
  if (session.kind !== 'remote' && !opensInPcWindow()) openTerminal(session);
}

// Self-gated to the Jobs tab, like the module's own fetchJobs: the poll
// and boot call it on every tab, and only a Jobs visit loads the tab.
export function fetchJobs() {
  const jobs = jobsTab.loaded();
  if (jobs) return jobs.fetchJobs();
  if (state.tab !== 'jobs') return Promise.resolve();
  return use(jobsTab, function (m) { return m.fetchJobs(); });
}

// Self-gated to the Board tab like fetchJobs above: only a visit loads it.
export function fetchBoard() {
  const board = boardTab.loaded();
  if (board) return board.fetchBoard();
  if (state.tab !== 'board') return Promise.resolve();
  return use(boardTab, function (m) { return m.fetchBoard(); });
}

// The registry read: drawn by the Code and Apps tabs once their code has
// loaded, read alone before (the Board keys its issue actions on it). Code
// that lands while a lone read is in flight draws that read when it ends.
export function fetchApps() {
  const views = appsView.loaded();
  if (views) return views.apps.fetchApps();
  return readApps().then(function () {
    const landed = appsView.loaded();
    if (landed) landed.apps.showAppsRead();
  });
}

// Self-gated to the Apps tab, like the module's own fetchRunningApps.
export function fetchRunningApps() {
  const views = appsView.loaded();
  if (views) return views.apps.fetchRunningApps();
  if (state.tab !== 'apps') return Promise.resolve();
  return use(appsView, function (m) { return m.apps.fetchRunningApps(); });
}

// Self-gated to the Apps tab like the module's own fetchListeners: a visit
// loads the code and reads.
export function fetchListeners() {
  const views = appsView.loaded();
  return views ? views.listeners.fetchListeners() : Promise.resolve();
}

// Only the Code tab draws git flags: the boot, the poll and a visit call it
// on that tab alone, so a call before the code has loaded loads it.
export function refreshGitStatus(options) {
  const views = appsView.loaded();
  if (views) return views.coding.refreshGitStatus(options);
  if (state.tab !== 'claude') return Promise.resolve();
  return use(appsView, function (m) { return m.coding.refreshGitStatus(options); });
}

// main.js's boot on any tab but the Board, once the tabs are wired.
export function adoptApps(mods) {
  appsView.adopt(mods);
}

// Nothing is drawn before the Board's code has loaded.
export function renderBoard() {
  const board = boardTab.loaded();
  if (board) board.renderBoard();
}

// The ?board=<sid> deep link (main.js).
export function openBoardCard(sid) {
  return use(boardTab, function (m) { return m.openBoardCard(sid); });
}

// A page header's failing / not firing part (head-targets.js).
export function showJobsInTrouble(kind) {
  return use(jobsTab, function (m) { return m.showJobsInTrouble(kind); });
}

export function showJobLastRun(jobId) {
  return use(jobsTab, function (m) { return m.showJobLastRun(jobId); });
}

// main.js's Board-first boot, once the tabs are wired.
export function adoptBoard(mod) {
  boardTab.adopt(mod);
}

// The drawer module once loaded, else null: until then no drawer is open.
export function boardDrawerLoaded() {
  return boardDrawer.loaded();
}

// Resolves true once the drawer's code has loaded, false when it failed (the
// toast has said so).
export function loadBoardDrawer() {
  return use(boardDrawer, function () { return true; }).then(function (ok) { return ok === true; });
}

export function openRename(a) {
  return use(appsDialogs, function (m) { return m.openRename(a); });
}

export function scanApps() {
  return use(appsDialogs, function (m) { return m.runScan(); });
}

export function openPlanNoteSheet(o) {
  return use(planNoteSheet, function (m) { return m.openPlanNoteSheet(o); });
}

// Quiet like the card itself: a load that fails waits for the next poll.
export function pollJournal() {
  return journalCard().then(function (m) { return m.pollJournal(); }, function () {});
}

export function openChiefAnswers(plan, run, shown, startAt) {
  return use(answerSheet, function (m) { return m.openChiefAnswers(plan, run, shown, startAt); });
}

export function openOwnerAnswers(plan, run, startRef, kind) {
  return use(answerSheet, function (m) { return m.openOwnerAnswers(plan, run, startRef, kind); });
}

export function syncChiefAnswers(run) {
  lastChiefRun = run;
  const sheet = answerSheet.loaded();
  if (sheet) sheet.syncChiefAnswers(run);
}

// Runs `fn` with the composer kit; synchronously once it has loaded, so a
// re-rendered drawer mounts its reply box in the same frame.
export function withComposer(fn) {
  return use(composerKit, fn);
}

// The pop-out window's boot path (main.js, ?screen=1).
export function openScreenWindow() {
  return use(screenView, function (m) { return m.openScreenWindow(); });
}

// Every config read redraws Settings; before its code has loaded there is
// nothing to redraw, and the load draws the config itself.
export function renderSettingsValues() {
  const s = settingsPane.loaded();
  if (s) s.sheets.renderSettingsValues();
}

export function renderPerformance(cfg) {
  const s = settingsPane.loaded();
  if (s) s.performance.renderPerformance(cfg);
}

export function renderSpeech(cfg) {
  const s = settingsPane.loaded();
  if (s) s.speech.renderSpeech(cfg);
}

export function renderServing(cfg) {
  const s = settingsPane.loaded();
  if (s) s.serving.renderServing(cfg);
}

export function renderMirrorBrowser(body) {
  const s = settingsPane.loaded();
  if (s) s.mirror.renderMirrorBrowser(body);
}

export function renderPhotoCompression(body) {
  const s = settingsPane.loaded();
  if (s) s.photos.renderPhotoCompression(body);
}

export function renderNetworkAccess(body) {
  const s = settingsPane.loaded();
  if (s) s.network.renderNetworkAccess(body);
}

export function renderLaunchPresetsEditor() {
  const s = settingsPane.loaded();
  if (s) s.presets.renderLaunchPresetsEditor();
}

// tabs.js's openSettingsAt: an empty state's fix, or the Board's chief gear.
export function revealSettingsField(el) {
  return use(settingsPane, function (s) { return s.sheets.revealSettingsField(el); });
}

// tabs.js's openDocumentAt: a link to one of the built-in documents from outside Settings.
export function revealDocument(id) {
  return use(settingsPane, function (s) { return s.documents.openDocumentById(id); });
}

// Self-gated to the Team OS tab like fetchJobs: the boot and a Settings
// folder change call it on every tab, and only a visit loads the tab.
export function fetchSkills() {
  const team = teamOsTab.loaded();
  if (team) return team.fetchSkills();
  if (state.tab !== 'teamos') return Promise.resolve();
  return use(teamOsTab, function (m) { return m.fetchSkills(); });
}

// The skills' running marks and the Running list follow each sessions poll; a
// tab that has not loaded has none to redraw.
export function renderTeamOsRunning() {
  const team = teamOsTab.loaded();
  if (team) team.renderRunning();
}

// The tab builds its model list when it loads; until then there is none.
export function setTeamOsModelOptions() {
  const team = teamOsTab.loaded();
  if (team) team.setTeamOsModelOptions();
}

// A tab's pane draws before its code lands, so a tap that beats the code is
// held and replayed once it has, never dropped. Held in the capture phase,
// it reaches the usage log once: as the replay. The page head's buttons
// (theme, Settings, load) are wired at boot and pass straight on.
function holdPaneTaps(selector, get) {
  const pane = document.querySelector(selector);
  if (!pane) return;
  pane.addEventListener('click', function (ev) {
    if (get.loaded()) return;
    const control = ev.target.closest('button, a[href], summary, [role="button"], [role="tab"]');
    if (!control || control.closest('.page-head')) return;
    ev.preventDefault();
    ev.stopPropagation();
    use(get, function () { control.click(); });
  }, true);
}

// The openers that sit outside their own view: the Usage card's menu (Usage
// details and History), the PC load sheet's Screen row, and a first visit to the Jobs, Board, Code
// or Apps tab.
export function wireViewOpeners() {
  document.addEventListener('launcher:tab', function (ev) {
    const tab = ev.detail && ev.detail.tab;
    if (tab === 'jobs' && !jobsTab.loaded()) fetchJobs();
    // Once loaded, board.js's own tab listener runs the visit.
    if (tab === 'board' && !boardTab.loaded()) {
      use(boardTab, function (m) { m.openBoardTab(); });
    }
    // Once loaded, team-os.js's own tab-click listener reads on each visit.
    if (tab === 'teamos' && !teamOsTab.loaded()) {
      use(teamOsTab, function (m) {
        m.fetchSkills().catch(function () {});
        m.fetchRecapStatus().catch(function () {});
      });
    }
    if (tab === 'settings' && !settingsPane.loaded()) prefetch(settingsPane);
    // Once loaded, apps.js's own Apps tab listener reads on each visit; the
    // Code tab's git read is main.js's tab listener, through refreshGitStatus.
    if (tab === 'apps' && !appsView.loaded()) {
      use(appsView, function (m) {
        m.apps.fetchRunningApps().catch(function () {});
        m.listeners.fetchListeners().catch(function () {});
      });
    }
    if (tab === 'claude' && !appsView.loaded()) prefetch(appsView);
  });
  holdPaneTaps('#paneJobs', jobsTab);
  holdPaneTaps('#paneBoard', boardTab);
  holdPaneTaps('#paneTeamOS', teamOsTab);
  holdPaneTaps('#paneSettings', settingsPane);
  holdPaneTaps('#paneApps', appsView);
  // The Code tab's session list draws without that code; its projects card
  // does not.
  holdPaneTaps('#paneClaude .projects-card', appsView);
  if (document.getElementById('progressSheet')) {
    wireUsageMenu(function () {
      use(progressSheet, function (m) { return m.openProgressSheet(); });
    });
  }
  const screenRow = document.getElementById('cpuSheetScreen');
  if (screenRow && document.getElementById('screenView')) {
    screenRow.addEventListener('click', function () {
      const sheet = document.getElementById('cpuSheet');
      if (sheet && sheet.open) sheet.close();
      use(screenView, function (m) { return m.openScreen(); });
    });
  }
}

// The session views start loading at once for a deep link that opens one.
export function startSessionViews() {
  prefetch(sessionViews);
}

// Once the list has drawn, load every view, so the first tap on one opens
// as fast as it did when they loaded with the page. The loads queue by how
// soon a tap needs them, because on a phone link whatever loads alongside a
// view delays it: the open tab's own code (on the Board, the list can draw
// before it lands), then the session views and the Code and Apps tabs' code
// (which a Board-first boot left out), then the terminal's scripts, then the
// rest once the phone goes idle. Safari has no requestIdleCallback; a short
// timer stands in.
const PREFETCH_IDLE_TIMEOUT_MS = 3000;
const PREFETCH_FALLBACK_MS = 300;

function prefetch(get) {
  return get().catch(function () { /* the first open retries and reports it */ });
}

function terminalUnreachable() {
  return !!(state.status && state.status.terminal && state.status.terminal.reachable === false);
}

// The xterm stack (~95 KB gzipped) is the largest part of a first Terminal
// open. Its stylesheet is only fetched here, because applying it restyles the
// page; the open applies it. A terminal this origin cannot reach never opens,
// so it gets no stack. A failed load is left for the open to retry.
function warmSessionOpen() {
  const loads = [loadSessionModules().then(function (m) { m.timeStamp.warmTimeFormat(); })];
  if (!terminalUnreachable()) {
    loads.push(import('../terminal/xterm-loader.js').then(function (m) { return m.loadXtermScripts(); }));
  }
  return Promise.all(loads).catch(function () {});
}

// A tap that opens a terminal before the session views have loaded fetches
// the xterm stack alongside them, not after them.
function startTerminalFor(session, wantMode) {
  if (sessionViews.loaded() || !session || terminalUnreachable() || !terminalAvailable(session)) return;
  if (resolveSessionMode(session, wantMode) !== 'terminal') return;
  import('../terminal/xterm-loader.js').then(function (m) { return m.loadXterm(); }).catch(function () {});
}

// `statusReady` settles once the boot's status read has, which says whether
// this origin can reach the terminal at all.
export function prefetchViews(statusReady) {
  const first = state.tab === 'board' ? prefetch(boardTab) : Promise.resolve();
  const views = first.then(function () { return Promise.all([prefetch(sessionViews), prefetch(appsView)]); });
  const run = function () {
    [boardTab, boardDrawer, planNoteSheet, appsDialogs, composerKit, answerSheet, jobsTab, teamOsTab, settingsPane, screenView,
      progressSheet].forEach(prefetch);
  };
  Promise.all([views, statusReady]).then(warmSessionOpen).then(whenVisible).then(function () {
    if (typeof window.requestIdleCallback === 'function') {
      window.requestIdleCallback(run, { timeout: PREFETCH_IDLE_TIMEOUT_MS });
    } else {
      setTimeout(run, PREFETCH_FALLBACK_MS);
    }
  });
}
