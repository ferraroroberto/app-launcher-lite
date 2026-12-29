/* Terminal bar ⋮ session menu + the floating "Latest" pill.
 *
 * The bar carries only ‹ Back · title · context ring (context-ring.js) ·
 * Terminal⇄Chat toggle (* session-overlay.js) · ⋮ — no permanent
 * ✕ Kill or ↓ Jump control, so the bar fits a 390px phone without
 * scrolling.
 *
 *   ⋮ menu — Rename · Copy link · Download snapshot · Changed files · Show repo diff · Links ·
 *   Sub-agents (once the chat has seen one) ·
 *   [Hide/Show steps · Hide/Show automatic, Chat mode only] · Full screen (narrow layout) ·
 *   Compact (a Copilot session, either mode) · Stop (a PTY session) · Stop and kill. Every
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
  copySessionLink, detachedSendRefused, openSessionRename, sendOutcome,
  sendSessionMessage, sessionTitle, stopSession,
} from '../sessions/sessions.js';
import { openRepoDiff, openSessionChanges } from '../changes/changes-overlay.js';
import { openLinks } from '../links/links-sheet.js';
import { openSubagents } from '../subagents/subagents-sheet.js';
import { hasLinks, hasTranscriptReader } from '../sessions/session-modes.js';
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

// Agents whose composer runs /compact when it arrives as a message; any other
// agent would take it as a prompt. Probed live on Copilot CLI 1.0.114: idle, and
// mid-turn (it ran once the turn ended). An absent agent field reads as Copilot.
const COMPACT_AGENTS = ['copilot'];

// Whether ⋮ Compact applies: an agent known to run /compact, whose input route
// is open (a detached agent never probed for console input is not).
function canCompact(s) {
  if (!s || detachedSendRefused(s)) return false;
  return COMPACT_AGENTS.indexOf(String(s.agent || 'copilot').toLowerCase()) !== -1;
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

// Stop: interrupt the agent's current action and keep the session. Ctrl+C
// is Copilot CLI's interrupt (its footer says so; Esc does not stop a running
// tool call, probed on CLI 1.0.129); it goes over the live terminal's input
// channel, the same route the on-screen keys take. A detached session has no PTY.
const STOP_ITEM = {
  dataset: { item: 'overlay-stop-action-btn', track: 'terminal.stop-action' },
  glyph: 'square', label: 'Stop', ariaLabel: 'Stop current action',
  hidden: function () { const s = currentSession(); return !s || s.kind === 'remote'; },
  onTap: stopCurrentAction,
};

// The shared ↓ Latest pill (latest-pill.js) over the xterm buffer,
// created by wireTerminalMenu().
let latestPill = null;

export function wireTerminalMenu() {
  const menuEl = terminalMenu.attach('terminal', els.terminalMenu, [
    {
      dataset: { track: 'terminal.rename' },
      glyph: 'pencil', label: 'Rename', ariaLabel: 'Rename session',
      onTap: renameCurrentSession,
    },
    {
      dataset: { track: 'terminal.copy-link' },
      glyph: 'link', label: 'Copy link', ariaLabel: 'Copy session link',
      onTap: copyCurrentSessionLink,
    },
    // Download snapshot: the conversation as one offline HTML file, in both
    // modes (snapshot-export.js). Needs a transcript to read.
    {
      dataset: { item: 'overlay-snapshot-btn', track: 'session.snapshot' },
      glyph: 'download', label: 'Download snapshot',
      hidden: function () { return !readsTranscript(currentSession()); },
      onTap: function () {
        const s = currentSession();
        if (s) downloadSnapshot(s);
      },
    },
    // Changed files: every file this session edited, folded from
    // its transcript into the changes panel. In both modes.
    {
      dataset: { track: 'terminal.changed-files' },
      glyph: 'file-diff', label: 'Changed files',
      hidden: function () { return !readsTranscript(currentSession()); },
      onTap: function () {
        const s = currentSession();
        if (s) openSessionChanges(s, sessionTitle(s));
      },
    },
    REPO_DIFF_ITEM,
    LINKS_ITEM,
    SUBAGENTS_ITEM,
    // Chat-only: the transcript bar's 👁 and 🔄 moved here when the
    // transcript became a pane of this overlay. Absent from the DOM in
    // Terminal mode (function-valued `hidden`, the row menu). The step lines
    // show by default, so the item reads "Hide steps" first.
    {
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
    },
    HIDE_AUTOMATIC_ITEM,
    FULLSCREEN_ITEM,
    // Compact: /compact through the verified /input route Chat's Send uses, in
    // either mode, so the toast names the host's verdict instead of assuming
    // the send landed.
    {
      dataset: { item: 'overlay-compact-btn', track: 'session.compact' },
      glyph: 'chevrons-down-up', label: 'Compact', ariaLabel: 'Compact conversation',
      hidden: function () { return !canCompact(currentSession()); },
      onTap: compactCurrentSession,
    },
    STOP_ITEM,
    {
      dataset: { item: 'action-stop-close', track: 'terminal.stop-kill' }, glyph: 'x', danger: true,
      label: 'Stop and kill', ariaLabel: 'Stop and kill session',
      // stopSession() keeps the chief confirm and closes the overlay
      // once the session it is showing stops.
      onTap: function () {
        const s = currentSession();
        if (s) stopSession(s);
      },
    },
  ]);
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

// The menu's Compact.
function compactCurrentSession() {
  const s = currentSession();
  if (!canCompact(s)) return;
  sendSessionMessage(s.session_id, '/compact').then(
    function (verdict) {
      const outcome = sendOutcome(verdict);
      toast('Compact: ' + outcome.text, outcome.kind, { icon: 'chevrons-down-up' });
    },
    function (exc) { apiFailToast('Compact failed', exc); }
  );
}

// Two Ctrl+C back to back make an idle Copilot exit, which would end the
// session Stop promises to keep; a second press about 3 s later left it
// running (probed on CLI 1.0.129). A Stop inside this window sends nothing.
const STOP_REPEAT_GUARD_MS = 4000;
let lastStop = { sid: null, at: 0 };

// The menu's Stop. The toast says what happened to the key: written to the
// live terminal, held back because a Stop just went in, or not sent because
// no terminal is connected yet (a view opened straight into Chat connects it
// on the first Terminal tap).
function stopCurrentAction() {
  const s = currentSession();
  if (!s) return;
  const t = liveTerminalFor(s);
  if (!t) {
    toast('Stop not sent: show Terminal once to connect it', 'error', { icon: 'square' });
    return;
  }
  const now = Date.now();
  if (lastStop.sid === s.session_id && now - lastStop.at < STOP_REPEAT_GUARD_MS) {
    toast('Stop already sent: a second Ctrl+C this soon would close Copilot', '', { icon: 'square' });
    return;
  }
  lastStop = { sid: s.session_id, at: now };
  t.ws.send(JSON.stringify({ type: 'input', data: CTRL_KEY_BYTES.c }));
  toast('Stop: Ctrl+C sent to the agent, the session stays open', 'good', { icon: 'square' });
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
