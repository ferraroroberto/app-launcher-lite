/* What kind of session a row is (chief, job run), the session commands' one
   set of names, and the confirm wording for quitting or restarting one. */
import { fmtDuration } from './format.js';

// Every menu that offers a session command takes its words, glyph and tone from
// here, so the Code list, the session view, the Board drawer and Team OS cannot
// name one action two ways. Interrupt leaves the session open; Quit session
// ends it. The words match the main app (app-launcher), whose Hand to chief,
// Release from chief and Background tasks have no counterpart here.
export const SESSION_COMMANDS = {
  interrupt: { glyph: 'square', label: 'Interrupt', ariaLabel: 'Interrupt the current action' },
  compact: { glyph: 'chevrons-down-up', label: 'Compact', ariaLabel: 'Compact conversation' },
  compactQuit: { glyph: 'chevrons-down-up', label: 'Compact and quit', ariaLabel: 'Compact the session, then quit it' },
  restart: { glyph: 'rotate-ccw', label: 'Restart', ariaLabel: 'Restart session' },
  rename: { glyph: 'pencil', label: 'Rename', ariaLabel: 'Rename session' },
  copyLink: { glyph: 'link', label: 'Copy link', ariaLabel: 'Copy session link' },
  copyPath: { glyph: 'copy', label: 'Copy path', ariaLabel: 'Copy the project path' },
  quit: { glyph: 'octagon-x', label: 'Quit session', ariaLabel: 'Quit session', danger: true },
};
// A row's swipe-right has room for the verb alone.
export const QUIT_SWIPE = { glyph: 'octagon-x', label: 'Quit', tone: 'danger' };

// The standing fleet chief (cross-tab parity): one label="chief"
// PTY session. Same label-first, name-fallback match everywhere a session
// might be the chief — a session-host that predates the label field still
// reports the chief's launch name, so the fallback keeps crown/tint/confirm
// working across that host's last pre-label run. Single source of truth for
// board.js (card rendering), sessions.js (Coding tab rows + stop guard), and
// terminal.js (overlay title) — do not re-derive this check independently.
export function isChiefSession(s) {
  return !!s && (s.label === 'chief' || (s.kind === 'pty' && s.name === 'chief'));
}
// The themed confirm's wording (confirmDialog, never a native
// confirm()). Same words as the native dialogs they replaced.
export const CHIEF_QUIT_CONFIRM = { title: 'Quit the chief session?', action: 'Quit' };

// A scheduled job's own claude session: the session-state hook flags it when
// the job runner's env is present, and the Jobs card already tracks the run.
// Strict `true`, so a card without the field is an ordinary session.
export function isJobRunSession(s) {
  return !!s && s.job_run === true;
}
// A managed session has its conversation somewhere else (the Board chat bar)
// or is a job runner's own orchestrator, so it never counts as work waiting
// on the owner. Adding a managed kind is one more clause here.
export function isManagedSession(s) {
  return isChiefSession(s) || isJobRunSession(s);
}
// True for a card the Board's lanes and every waiting count must leave out:
// any managed session, the chief included (it keeps its Coding tab row).
// A chief the server stamped with `mailbox_unread_seconds` missed its wake,
// which is the owner's to see, so it stays on until it reads its mailbox.
export function isOffBoard(item) {
  if (isChiefSession(item) && item.mailbox_unread_seconds != null) return false;
  return isManagedSession(item);
}
// Adds a line under a chief row saying why the doorbell has not rung it for
// waiting mail; none while it has held for under a minute (a chief finishing
// its turn is no news). It wraps: a phone would cut the reason itself.
export function appendHeldRing(row, item) {
  const held = item.doorbell_held;
  if (!held || held.age_seconds < 60) return;
  const line = document.createElement('span');
  line.className = 'action-row-meta';
  line.textContent = 'no ring ' + fmtDuration(held.age_seconds) + ': ' + held.why;
  (row.main.querySelector('.action-row-text') || row.main).appendChild(line);
  row.main.setAttribute('aria-label', row.main.getAttribute('aria-label') + ', ' + line.textContent);
}
export function sessionRestartConfirm(name) {
  return {
    title: 'Restart ' + name + '?',
    message: 'The session quits and a new one resumes the same conversation in the same folder. ' +
      'The worktree, branch and uncommitted files stay as they are.',
    action: 'Restart',
  };
}
export const CHIEF_RESTART_CONFIRM = {
  title: 'Restart the chief?',
  message: 'It will stop the current one gracefully and resume the same ' +
    'conversation (falling back to a fresh one only if nothing is resumable).',
  action: 'Restart',
};
