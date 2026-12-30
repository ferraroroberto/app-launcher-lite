/* The #resume/<conversation-id> deep link: another fleet app opens one
 * Copilot conversation in this launcher's session view.
 *
 * Shape: `#resume/<id>`, or `#resume/<id>?project=<coding project id>` where
 * the linking app knows the project. One server call resolves it
 * (`GET /api/claude-code/resolve-conversation/<id>`): a live session on that
 * conversation is opened as it is, and only a conversation with no live
 * session is launched resumed. The server re-checks under a per-conversation
 * lock at launch, so two clicks never start two sessions on one
 * conversation. The link carries the id only, never a token: the routes keep
 * the passkey gate of every session open.
 *
 * main.js loads this module only when the page's hash is such a link, so the
 * first load of every other visit carries none of it. The hash is cleared as
 * soon as it is read, so a reload never re-runs it, and the browser's Back
 * returns to the linking app.
 */

import { apiFailToast, jsonApi, toast } from '../api.js';
import { forgetSessionOrigin, openSessionOverlay } from '../shell/lazy-views.js';
import { fetchSessions, listedRow } from '../sessions/sessions.js';
import { usage } from '../shell/usage.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { estimateTermSize } from './launch-size.js';

const ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const PROJECT_RE = /^[A-Za-z0-9_.-]{1,128}$/;

// `{id, project}` from a location hash, or null when it is not a resume link.
// A malformed id is still a link (`id: ''`), so it gets a toast, not silence.
export function parseResumeHash(hash) {
  const m = /^#resume\/([^?]*)(?:\?(.*))?$/.exec(String(hash || ''));
  if (!m) return null;
  let id = '';
  try { id = decodeURIComponent(m[1]).trim().toLowerCase(); } catch (_) { /* malformed escape: no id */ }
  const project = new URLSearchParams(m[2] || '').get('project') || '';
  return { id: ID_RE.test(id) ? id : '', project: PROJECT_RE.test(project) ? project : '' };
}

function clearHash() {
  window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
}

function elapsed(t0) {
  return Math.round(performance.now() - t0);
}

async function launchResumed(link, found, t0) {
  const size = estimateTermSize();
  // Always the page's own session view: the link's promise is "show it
  // here". The pull gate is for starting new work, and this reopens work in
  // the folder it already ran in, so it does not wait on one.
  const payload = {
    agent: 'copilot', mode: 'pty', resume_id: link.id, ignore_behind: true,
    in_page: true, rows: size.rows, cols: size.cols,
  };
  toast('Resuming ' + (found.name || 'conversation') + '…', 'ok');
  const body = await jsonApi('/api/apps/' + encodeURIComponent(found.app_id) + '/launch', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
  if (!body || !body.session) throw new Error('The launch returned no session');
  openSessionOverlay(body.session);
  forgetSessionOrigin();
  fetchSessions().catch(function () {});
  usage.track('resume-link.launched');
  console.info('[resume-link] launched ' + link.id.slice(0, 8) + ': overlay open in ' + elapsed(t0) + ' ms');
}

let inFlight = '';

// Open the conversation a resume link names. Resolves once the overlay is
// open or a toast has said why not; never rejects.
export async function openResumeLink(link) {
  if (!link) return;
  clearHash();
  if (!link.id) {
    toast('That link does not name a Copilot conversation', 'warn');
    return;
  }
  if (inFlight === link.id) return;
  inFlight = link.id;
  const t0 = performance.now();
  try {
    const q = link.project ? '?project=' + encodeURIComponent(link.project) : '';
    const found = await terminalJsonApi('/api/claude-code/resolve-conversation/' + link.id + q);
    if (found.live_sid) {
      // The list's own row when it has one (it carries the fields the
      // overlay's mode pick reads); else the session-host row the server sent.
      openSessionOverlay(listedRow(found.live_sid) || found.session);
      forgetSessionOrigin();
      usage.track('resume-link.live');
      console.info('[resume-link] live ' + link.id.slice(0, 8) + ': overlay open in ' + elapsed(t0) + ' ms');
    } else if (found.busy) {
      toast('That conversation is already running in a Copilot process on this PC: open it from the Code tab', 'warn');
    } else if (!found.app_id) {
      toast('That conversation ran in a folder that is not a Coding project here', 'warn');
    } else if (!found.resumable) {
      toast('That conversation has no prompt yet, so there is nothing to resume', 'warn');
    } else {
      await launchResumed(link, found, t0);
    }
  } catch (exc) {
    if (exc && exc.status === 404) toast('This PC has no conversation ' + link.id, 'warn');
    else apiFailToast('Could not open the conversation', exc);
  } finally {
    inFlight = '';
  }
}

// The link in the page's own URL, opened now.
export function openResumeLinkFromUrl() {
  return openResumeLink(parseResumeHash(window.location.hash));
}
