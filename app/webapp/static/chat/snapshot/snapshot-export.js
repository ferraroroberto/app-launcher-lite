/* Session ⋮ › Download snapshot: read the whole transcript, build the file
 * (snapshot-page.js) and save it to this device.
 *
 * Saving takes a second tap. Reading a long transcript takes several requests,
 * and iOS drops a download started after an await, so the file is built first
 * and the confirm sheet's Save file downloads it from inside its own tap.
 * Nothing is uploaded: the reads are the Chat view's own GET routes.
 */

import { state } from '../../state.js';
import { apiFailToast, jsonApi, sessionRoute, toast } from '../../api.js';
import { confirmDialog } from '../../widgets/confirm-dialog.js';
import { projectFolder, sessionDeepLink, sessionTitle } from '../../sessions/sessions.js';
import { automaticDefault } from '../automatic-fold.js';
import { isChiefSession } from '../../shared/session-kinds.js';
import { automaticIsHidden, chatPaneSession } from '../session-transcript.js';
import { fetchEntryText } from '../transcript/transcript-render.js';
import { reasonCopy } from '../transcript/transcript-reasons.js';
import { conversationEntries, snapshotFileName } from './snapshot-model.js';
import { buildSnapshotHtml } from './snapshot-page.js';

// The transcript route's own ceiling on turns per page.
const PAGE_LIMIT = 100;

let busy = false;

// Every page back to the first line, oldest first. A page that cannot be read
// fails the whole read: a file silently missing its start would pass for the
// whole conversation.
async function readTranscript(sid) {
  let entries = [];
  let before = null;
  let logId = null;
  do {
    const query = new URLSearchParams({ limit: String(PAGE_LIMIT) });
    if (before != null) query.set('before', String(before));
    const body = await jsonApi(sessionRoute(sid, '/transcript?' + query.toString()));
    if (!body.available) throw new Error(reasonCopy(body.reason, body.missing));
    if (logId && body.log_id && body.log_id !== logId) {
      throw new Error('the session moved to another transcript while it was read, try again');
    }
    logId = body.log_id || logId;
    entries = (body.entries || []).concat(entries);
    if (before != null && body.next_cursor != null && body.next_cursor >= before) {
      throw new Error('the transcript did not page back to its start');
    }
    before = body.next_cursor;
  } while (before != null);
  return entries;
}

// A long turn arrives capped; the file takes the full text. One that cannot be
// read keeps its capped text and is counted, so the file can say so.
async function uncap(sid, entries) {
  let cut = 0;
  const out = [];
  for (const e of entries) {
    if (!e.truncated) {
      out.push(e);
      continue;
    }
    let full = null;
    if (e.offset != null) {
      try {
        full = await fetchEntryText(sid, e);
      } catch (exc) {
        console.warn('snapshot: a long message stays cut short', exc);
      }
    }
    const next = full ? Object.assign({}, e, { text: full.text || '', truncated: !!full.truncated }) : e;
    if (next.truncated) cut += 1;
    out.push(next);
  }
  return { entries: out, cut: cut };
}

function hidesAutomatic(s) {
  const sid = s.session_id;
  return chatPaneSession() === sid ? automaticIsHidden() : automaticDefault(sid, isChiefSession(s));
}

function saveFile(name, html, host) {
  // Opaque bytes, never text/html: a blob page would run with this origin.
  const url = URL.createObjectURL(new Blob([html], { type: 'application/octet-stream' }));
  const a = document.createElement('a');
  a.dataset.track = 'session.snapshot-save';
  a.href = url;
  a.download = name;
  a.hidden = true;
  host.appendChild(a);
  a.click();
  a.remove();
  // Long enough for a browser that asks before it reads the bytes.
  window.setTimeout(function () { URL.revokeObjectURL(url); }, 60000);
}

function offerSave(name, html, count) {
  const ok = document.getElementById('confirmDialogOk');
  // Capture, so the download starts inside the tap, ahead of the sheet closing.
  const onSave = function () { saveFile(name, html, ok.parentElement); };
  ok.addEventListener('click', onSave, true);
  return confirmDialog({
    title: 'Snapshot ready',
    message: name + ' · ' + count + ' message' + (count === 1 ? '' : 's') + '. Saved to this device only.',
    action: 'Save file',
    tone: 'primary',
  }).finally(function () { ok.removeEventListener('click', onSave, true); });
}

async function buildSnapshot(session, sub) {
  const sid = session.session_id;
  const read = await uncap(sid, conversationEntries(sub ? sub.entries : await readTranscript(sid)));
  if (!read.entries.length) return null;
  // The list's row may have landed or moved on while the pages were read.
  const s = (state.sessions || []).find(function (x) { return x.session_id === sid; }) || session;
  const takenAt = new Date();
  const repo = projectFolder(s) || s.name || 'session';
  const title = (sub && sub.name) || sessionTitle(s) || repo;
  const html = buildSnapshotHtml(read.entries, {
    agent: String(s.agent || 'copilot').toLowerCase(),
    hideAutomatic: hidesAutomatic(s),
    startInTerminal: !sub && !!state.sessionView && state.sessionView.mode === 'terminal',
    textSize: document.documentElement.dataset.textsize,
    meta: {
      repo: repo, title: title, model: (sub ? sub.model : s.model) || '', takenAt: takenAt.getTime(),
      launcherLink: sessionDeepLink(sid), webLink: s.web_url || '', cut: read.cut,
    },
  });
  return { name: snapshotFileName(repo, title, takenAt), html: html, count: read.entries.length };
}

// `sub` ({name, model, entries}) saves one open sub-agent's conversation instead.
export async function downloadSnapshot(session, sub) {
  if (busy) return;
  busy = true;
  toast('Preparing snapshot…', '', { icon: 'download' });
  try {
    const file = await buildSnapshot(session, sub);
    // The reader left this session while it was read: no sheet over another.
    if (!state.sessionView || state.sessionView.session.session_id !== session.session_id) return;
    if (!file) {
      toast('Nothing in the transcript to save yet', '', { icon: 'messages-square' });
      return;
    }
    // Not awaited: the sheet may stay open, and a new request must not wait on it.
    offerSave(file.name, file.html, file.count);
  } catch (exc) {
    apiFailToast('Snapshot failed', exc);
  } finally {
    busy = false;
  }
}
