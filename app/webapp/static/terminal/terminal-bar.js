/* Terminal bar ⋮ session menu + the floating "Latest" pill.
 *
 * The bar carries only ‹ Back · title · context ring (context-ring.js) ·
 * Terminal⇄Chat toggle (* session-overlay.js) · ⋮ — no permanent
 * ✕ Kill or ↓ Jump control, so the bar fits a 390px phone without
 * scrolling.
 *
 *   ⋮ menu — Interrupt (a PTY session) · Compact · Compact and quit (a Copilot session) ·
 *   Restart · Rename · Copy link · Copy path · Download snapshot · Changed files ·
 *   Show repo diff · Links · Sub-agents (once the chat has seen one) ·
 *   [Hide/Show steps · Hide/Show automatic, Chat mode only] · Full screen (narrow layout) ·
 *   Quit session. Session commands first (mildest to most destructive), view and info next,
 *   Quit session last; their names come from SESSION_COMMANDS (shared/session-kinds.js). Every
 *   item carries a data-track id, so each tap lands in the usage log. Copy link is the
 *   sessions list's copySessionLink. Built once on the vendored row-menu component
 *   (the same one as the sessions-list gear); the chat-only rows are
 *   declared with function-valued `hidden`, so the menu re-evaluates them
 *   on every open and they are simply absent from the DOM in Terminal
 *   mode. Every item resolves the open session when tapped, so one menu
 *   serves whichever session the overlay shows.
 *
 *   Latest pill — shown only while the viewport is more than one screen
 *   above the tail; a tap jumps back down and the pill hides again. It is
 *   a child of #terminalHost, so the Chat pane hides it with the terminal.
 */

import { els, state } from '../state.js';
import { apiFailToast, toast } from '../api.js';
import {
  canCompact, compactSession, copyProjectPath, copySessionLink, openSessionRename,
  restartChief, restartSession, sessionTitle, stopSession,
} from '../sessions/sessions.js';
import { canCompactQuit, compactAndQuit, isCompactQuitting } from '../sessions/compact-quit.js';
import { SESSION_COMMANDS, isChiefSession } from '../shared/session-kinds.js';
import { openRepoDiff, openSessionChanges } from '../changes/changes-overlay.js';
import { openLinks } from '../links/links-sheet.js';
import { openSubagents } from '../subagents/subagents-sheet.js';
import { canRestart, hasLinks, hasTranscriptReader } from '../sessions/session-modes.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { createLatestPill } from '../composer/latest-pill.js';
import { refreshTerminalTitle, setTerminalTitleText } from './terminal-mirror.js';
import {
  automaticIsHidden, groupsAreHidden, knownSubagents, toggleAutomatic, toggleGroups,
} from '../chat/session-transcript.js';
import { liveTerminalFor } from '../chat/chat-send.js';
import { downloadSnapshot } from '../chat/snapshot/snapshot-export.js';
import { inChatMode } from '../sessions/session-overlay.js';
import { isWideLayout } from '../shell/layout.js';
import { sessionFullscreenOn, toggleSessionFullscreen } from './session-fullscreen.js';
import { CTRL_KEY_BYTES } from './terminal-keys-bytes.js';

// Drops below the overlay bar, right edges 8px in. The offset is measured
// from the bar's border box, so 1 here puts the menu 2px under its padding
// box, where it always sat (the bar's bottom border is 1px).
const terminalMenu = createRowMenu({
  className: 'terminal-menu',
  placement: {
    against: function (kebab) { return kebab.closest('.terminal-bar'); },
    offset: 1, inset: 8,
  },
});

// The open session as the list knows it (it carries kind / agent /
// manual_title for the chief guard and the rename dialog). Falls back to
// the object the overlay was opened with — a bare {session_id, name} for a
// ?session= deep link or a Board drill-down opened before the list loaded.
function currentSession() {
  const v = state.sessionView;
  if (!v) return null;
  const sid = v.session.session_id;
  const s = (state.sessions || []).find(function (x) {
    return x.session_id === sid;
  });
  return s || v.session;
}

export function closeTerminalMenu() {
  terminalMenu.close();
}

function notInChat() {
  return !inChatMode();
}

// Whether ⋮ Changed files and Download snapshot apply: any agent with a
// transcript reader (a missing agent reads as Claude), whose transcript both
// read.
function readsTranscript(s) {
  return !!s && hasTranscriptReader(s);
}

// Show repo diff: git's view of the whole checkout the session runs in, so it
// also holds work from outside this session. Any session with a folder, in either mode.
const REPO_DIFF_ITEM = {
  dataset: { item: 'overlay-repo-diff-btn', track: 'terminal.repo-diff' },
  glyph: 'git-branch', label: 'Show repo diff',
  hidden: function () { const s = currentSession(); return !s || !s.project_dir; },
  onTap: function () {
    const s = currentSession();
    if (s) openRepoDiff(s, sessionTitle(s));
  },
};

// Links: every artifact and URL the transcript mentioned, in both modes.
const LINKS_ITEM = {
  dataset: { item: 'overlay-links-btn', track: 'terminal.links' }, glyph: 'link', label: 'Links',
  ariaLabel: 'Show links',
  hidden: function () { return !hasLinks(currentSession()); },
  onTap: function () {
    const s = currentSession();
    if (s) openLinks(s);
  },
};

// Sub-agents: the ones this session launched, each opening in
// place of the main chat (subagents-sheet.js). Shown once the chat has read one, so a
// session with none keeps today's menu.
const SUBAGENTS_ITEM = {
  dataset: { item: 'overlay-subagents-btn', track: 'terminal.subagents' },
  glyph: 'messages-square', label: 'Sub-agents', ariaLabel: 'Show sub-agents',
  hidden: function () { const s = currentSession(); return !s || !knownSubagents(s.session_id); },
  onTap: function () {
    const s = currentSession();
    if (s) openSubagents(s);
  },
};

// Chat-only: fold the turns nobody typed (the chief's doorbell, a hook's hold,
// a compact summary) behind a divider. Sits beside Hide steps, which it works
// like.
const HIDE_AUTOMATIC_ITEM = {
  dataset: { item: 'overlay-hide-automatic-btn', track: 'chat.hide-automatic' },
  glyph: 'bell',
  label: function () { return automaticIsHidden() ? 'Show automatic' : 'Hide automatic'; },
  ariaLabel: function () {
    return automaticIsHidden()
      ? 'Show automatic: doorbell, hook-hold and compact-summary turns'
      : 'Hide automatic: doorbell, hook-hold and compact-summary turns';
  },
  hidden: notInChat,
  onTap: toggleAutomatic,
};

// Full screen: the session view over the whole phone screen
// (session-fullscreen.js). The wide layout docks the view beside the list, so
// it has no use there.
const FULLSCREEN_ITEM = {
  dataset: { item: 'overlay-fullscreen-btn', track: 'terminal.fullscreen' },
  glyph: 'maximize',
  label: function () { return sessionFullscreenOn() ? 'Exit full screen' : 'Full screen'; },
  hidden: isWideLayout,
  onTap: toggleSessionFullscreen,
};

// One shared session command with this menu's own hook, gate and action.
function command(name, own) {
  return Object.assign({}, SESSION_COMMANDS[name], own);
}

// Interrupt: end the agent's current action and keep the session. Ctrl+C
// is Copilot CLI's interrupt (its footer says so; Esc does not stop a running
// tool call, probed on CLI 1.0.129); it goes over the live terminal's input
// channel, the same route the on-screen keys take. A detached session has no PTY.
const INTERRUPT_ITEM = command('interrupt', {
  dataset: { item: 'overlay-stop-action-btn', track: 'terminal.stop-action' },
  hidden: function () { const s = currentSession(); return !s || s.kind === 'remote'; },
  onTap: interruptCurrentSession,
});

// Compact, in either mode.
const COMPACT_ITEM = command('compact', {
  dataset: { item: 'overlay-compact-btn', track: 'session.compact' },
  hidden: function () { return !canCompact(currentSession()); },
  onTap: function () { compactSession(currentSession()); },
});

const COMPACT_QUIT_ITEM = command('compactQuit', {
  dataset: { item: 'overlay-compact-quit-btn', track: 'terminal.compact-quit' },
  hidden: function () { return !canCompactQuit(currentSession()); },
  disabled: function () { const s = currentSession(); return !!s && isCompactQuitting(s); },
  hint: 'Already compacting',
  onTap: function () { compactAndQuit(currentSession()); },
});

// As on the row; a session the list has not named yet (no kind) offers none.
const RESTART_ITEM = command('restart', {
  dataset: { item: 'overlay-restart-btn', track: 'terminal.restart' },
  hidden: function () { const s = currentSession(); return !(s && s.kind && canRestart(s)); },
  onTap: function () { restartSession(currentSession()); },
});

// The chief restarts through its own lifecycle, as its row does.
const CHIEF_RESTART_ITEM = command('restart', {
  dataset: { item: 'overlay-chief-restart-btn', track: 'terminal.chief-restart' },
  ariaLabel: 'Restart the chief',
  hidden: function () { const s = currentSession(); return !isChiefSession(s) || s.alive === false; },
  onTap: function () { restartChief(els.terminalMenu, currentSession().session_id); },
});

const RENAME_ITEM = command('rename', {
  dataset: { track: 'terminal.rename' },
  onTap: renameCurrentSession,
});

const COPY_LINK_ITEM = command('copyLink', {
  dataset: { track: 'terminal.copy-link' },
  onTap: copyCurrentSessionLink,
});

const COPY_PATH_ITEM = command('copyPath', {
  dataset: { item: 'overlay-copy-path-btn', track: 'terminal.copy-path' },
  hidden: function () { const s = currentSession(); return !s || !s.project_dir; },
  onTap: function () {
    const s = currentSession();
    if (s) copyProjectPath(s.project_dir);
  },
});

// Download snapshot: the conversation as one offline HTML file, in both
// modes (snapshot-export.js). Needs a transcript to read.
const SNAPSHOT_ITEM = {
  dataset: { item: 'overlay-snapshot-btn', track: 'session.snapshot' },
  glyph: 'download', label: 'Download snapshot',
  hidden: function () { return !readsTranscript(currentSession()); },
  onTap: function () {
    const s = currentSession();
    if (s) downloadSnapshot(s);
  },
};

// Changed files: every file this session edited, folded from its transcript
// into the changes panel. In both modes.
const CHANGED_FILES_ITEM = {
  dataset: { track: 'terminal.changed-files' },
  glyph: 'file-diff', label: 'Changed files',
  hidden: function () { return !readsTranscript(currentSession()); },
  onTap: function () {
    const s = currentSession();
    if (s) openSessionChanges(s, sessionTitle(s));
  },
};

// Chat-only: the transcript bar's 👁 and 🔄 moved here when the
// transcript became a pane of this overlay. Absent from the DOM in
// Terminal mode (function-valued `hidden`, the row menu). The step lines
// show by default, so the item reads "Hide steps" first.
const HIDE_STEPS_ITEM = {
  dataset: { track: 'chat.hide-steps' },
  glyph: function () { return groupsAreHidden() ? 'eye' : 'eye-off'; },
  label: function () { return groupsAreHidden() ? 'Show steps' : 'Hide steps'; },
  ariaLabel: function () {
    return groupsAreHidden()
      ? 'Show steps: tool calls and system entries'
      : 'Hide steps: tool calls and system entries';
  },
  hidden: notInChat,
  onTap: toggleGroups,
};

const QUIT_ITEM = command('quit', {
  dataset: { item: 'action-stop-close', track: 'terminal.stop-kill' },
  // stopSession() keeps the chief confirm and closes the overlay
  // once the session it is showing quits.
  onTap: function () {
    const s = currentSession();
    if (s) stopSession(s);
  },
});

function inGroup(group, items) {
  return items.map(function (item) { return Object.assign({ group: group }, item); });
}

// The shared ↓ Latest pill (latest-pill.js) over the xterm buffer,
// created by wireTerminalMenu().
let latestPill = null;

export function wireTerminalMenu() {
  const commands = [
    INTERRUPT_ITEM, COMPACT_ITEM, COMPACT_QUIT_ITEM, RESTART_ITEM, CHIEF_RESTART_ITEM,
    RENAME_ITEM, COPY_LINK_ITEM, COPY_PATH_ITEM,
  ];
  const views = [
    SNAPSHOT_ITEM, CHANGED_FILES_ITEM, REPO_DIFF_ITEM, LINKS_ITEM, SUBAGENTS_ITEM,
    HIDE_STEPS_ITEM, HIDE_AUTOMATIC_ITEM, FULLSCREEN_ITEM,
  ];
  // Quit session is danger, so the menu puts it last under its own divider.
  const menuEl = terminalMenu.attach('terminal', els.terminalMenu,
    inGroup('commands', commands).concat(inGroup('view', views), [QUIT_ITEM])
  );
  if (menuEl) menuEl.dataset.surface = 'terminal.session-menu';

  latestPill = createLatestPill(els.terminalLatest, {
    isAway: function () {
      const t = state.terminal;
      if (!t || !t.term) return false;
      const b = t.term.buffer.active;
      return isScrolledAwayFromTail(b.viewportY, b.baseY, t.term.rows);
    },
    jump: function () {
      const t = state.terminal;
      if (t && t.term) t.term.scrollToBottom();
    },
  });
}

// The menu's Rename: the bar shows the new name at once.
function renameCurrentSession() {
  const s = currentSession();
  if (!s) return;
  const t = state.terminal;
  openSessionRename(s, function (title) {
    // manual_title wins in sessionTitle(), so the bar shows the new
    // name now instead of waiting for the next title poll (which
    // then keeps it in step); an empty title clears the override, as
    // on the server. No list fetch: the list stays unrendered under
    // the overlay, and closing it refreshes the list on the way out.
    // A detached session viewed in Chat has no terminal to refresh
    // through — set the bar title directly.
    s.manual_title = title;
    if (t && t === state.terminal && t.sid === s.session_id) {
      refreshTerminalTitle(t, s);
    } else {
      setTerminalTitleText(s);
    }
  });
}

// Two Ctrl+C back to back make an idle Copilot exit, which would end the
// session Interrupt promises to keep; a second press about 3 s later left it
// running (probed on CLI 1.0.129). An Interrupt inside this window sends nothing.
const INTERRUPT_REPEAT_GUARD_MS = 4000;
let lastInterrupt = { sid: null, at: 0 };

// The menu's Interrupt. The toast says what happened to the key: written to the
// live terminal, held back because an Interrupt just went in, or not sent because
// no terminal is connected yet (a view opened straight into Chat connects it
// on the first Terminal tap).
function interruptCurrentSession() {
  const s = currentSession();
  if (!s) return;
  const glyph = { icon: SESSION_COMMANDS.interrupt.glyph };
  const t = liveTerminalFor(s);
  if (!t) {
    toast('Interrupt not sent: show Terminal once to connect it', 'error', glyph);
    return;
  }
  const now = Date.now();
  if (lastInterrupt.sid === s.session_id && now - lastInterrupt.at < INTERRUPT_REPEAT_GUARD_MS) {
    toast('Interrupt already sent: a second Ctrl+C this soon would close Copilot', '', glyph);
    return;
  }
  lastInterrupt = { sid: s.session_id, at: now };
  t.ws.send(JSON.stringify({ type: 'input', data: CTRL_KEY_BYTES.c }));
  toast('Interrupt sent: Ctrl+C pressed, the session stays open', 'good', glyph);
}

// The menu's Copy link: no await before the clipboard write (copySessionLink).
function copyCurrentSessionLink() {
  const s = currentSession();
  if (s) copySessionLink(s);
}

// More than one screen of scrollback below the viewport → show the pill.
// A full-screen (alternate-buffer) agent has no scrollback, so it never
// shows there. Kept rather than unified with the scroll panes' 120px: a
// terminal scrolls in rows, and a screen is its natural "away" unit.
function isScrolledAwayFromTail(viewportY, baseY, rows) {
  return baseY - viewportY > rows;
}

export function updateLatestPill() {
  if (latestPill) latestPill.update();
}

// Keep the pill in step with one terminal's scroll position. Scrolling
// (touch, wheel, scrollToBottom), new output landing while scrolled up,
// and a reflow can each move the viewport off or back onto the tail.
// Coalesced to one check per frame by the pill; a stashed warm terminal
// is inert. Returns a disposer.
export function watchLatestPill(t) {
  const schedule = function () {
    if (latestPill && t === state.terminal) latestPill.schedule();
  };
  const subs = [
    t.term.onScroll(schedule),
    t.term.onWriteParsed(schedule),
    t.term.onResize(schedule),
  ];
  return function () {
    subs.forEach(function (d) { try { d.dispose(); } catch (_) {} });
  };
}
