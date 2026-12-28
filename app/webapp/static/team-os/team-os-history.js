/* Team OS conversation history: one skill's captured conversations in a sheet,
 * searched by a text box. A row is a title over one meta line, a status mark
 * for its live session and a kebab; the pinned ones are grouped on top and the
 * last one read or resumed is filled. On a touch screen a row swipes right to
 * Resume (Stop while it runs) and left to Pin; both are also the kebab's first
 * two items. The list
 * is the server's reading of the skill's conversations/ folder
 * (app/webapp/routers/settings/team_os.py); this file only draws it and asks
 * for the next read.
 *
 * Read opens the document sheet (team-os-content.js), which also owns the
 * log's Delete. Resume is handed to the tab's own launch (team-os.js) so it
 * follows the same model combo and Detached switch as every other launch.
 */

import { els } from '../state.js';
import { apiFailToast, jsonApi, logPollFailure, toast } from '../api.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { usage } from '../shell/usage.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { promptDialog } from '../widgets/confirm-dialog.js';
import { openFile, renameLogFile } from './team-os-content.js';
import { refreshLiveNow } from './live-now.js';
import { stopSession } from '../sessions/sessions.js';

// A search that waits for the typing to pause: one read per pause, not per key.
const SEARCH_PAUSE_MS = 300;

// A state with no glyph is drawn by its CSS.
const LIVE_MARK = {
  running: { label: 'Running' },
  waiting: { label: 'Waiting for you' },
  unknown: { label: 'Couldn’t check for a running session', glyph: 'circle-help' },
};

const historyMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

// The sheet is built on its first open, so the page itself carries none of it.
const SHEET = '<div class="detail-card">'
  + '<div class="detail-header">'
  + '<h2 id="teamOsHistoryTitle" class="teamos-sheet-title" tabindex="-1" autofocus>History</h2>'
  + '<button data-track="team-os-history.close" type="button" class="icon-button detail-close" aria-label="Close">'
  + icon('x') + '</button></div>'
  + '<label class="action-row-filter list-filter">' + icon('search')
  + '<input type="search" autocomplete="off" autocapitalize="none" spellcheck="false"'
  + ' placeholder="Search conversations" aria-label="Search conversations"></label>'
  + '<ul class="card-list action-rows teamos-history-list" aria-label="Conversations"></ul>'
  + '<div class="detail-actions">'
  + '<button data-track="team-os-history.done" type="button" class="button-primary detail-save-btn">Done</button>'
  + '</div></div>';

// The open sheet's parts and the skill it shows, null while closed.
let sheet = null;
let shown = null;
let onResume = null;
let searchTimer = 0;
// The newest read asked for; an answer to an older one is dropped.
let readSeq = 0;
// The conversation last read or resumed; its row keeps the fill until another is.
let selectedId = '';

function conversationId(c) {
  return (shown ? shown.key || shown.id : '') + '/' + c.file;
}

function paintSelected(li) {
  const on = li.dataset.id === selectedId;
  li.classList.toggle('is-selected', on);
  const main = li.querySelector('.action-row-main');
  if (on) main.setAttribute('aria-current', 'true');
  else main.removeAttribute('aria-current');
}

function select(c) {
  selectedId = conversationId(c);
  if (sheet) sheet.list.querySelectorAll('.teamos-history-item').forEach(paintSelected);
}

function listUrl(skill, query) {
  const base = '/api/team-os/sources/' + encodeURIComponent(skill.source) + '/skills/'
    + encodeURIComponent(skill.id) + '/conversations';
  return query ? base + '?q=' + encodeURIComponent(query) : base;
}

function note(text) {
  const li = document.createElement('li');
  li.className = 'muted small';
  li.textContent = text;
  return li;
}

function setNotes(texts) {
  historyMenu.endRender();
  sheet.list.replaceChildren.apply(sheet.list, texts.map(note));
}

// "2026-12-01 · archived · read only · The start of the summary"
function metaText(c) {
  return [c.date, c.archived ? 'archived' : '', c.resumable ? '' : 'read only', c.summary]
    .filter(Boolean).join(' · ');
}

// The row's live state. Anything the server did not say in its own words is
// not known, and never reads as "no session".
export function liveState(c) {
  return c.live === 'none' || LIVE_MARK[c.live] ? c.live : 'unknown';
}

// The status mark, or null when no session is attached.
export function liveMark(c) {
  const state = liveState(c);
  if (state === 'none') return null;
  const spec = LIVE_MARK[state];
  const mark = document.createElement('span');
  mark.className = 'teamos-live';
  mark.dataset.live = state;
  mark.setAttribute('role', 'img');
  mark.setAttribute('aria-label', spec.label);
  mark.title = spec.label;
  if (spec.glyph) mark.innerHTML = icon(spec.glyph);
  return mark;
}

function captureFile(c) {
  return { path: c.path, name: c.file, category: 'conversations' };
}

function readConversation(c) {
  if (!c.path) return;
  select(c);
  openFile(captureFile(c), shown.source);
}

function resumeRow(c) {
  select(c);
  onResume(shown, c);
}

// The sessions a running conversation's Stop ends. Empty for any other state,
// which keeps Resume.
function stopTargets(c) {
  return liveState(c) === 'running' ? (c.live_sessions || []) : [];
}

// Stop them the way the Code tab does. The full records are read first: the
// chief guard is decided from a session's label.
async function stopRow(c) {
  const ids = stopTargets(c);
  select(c);
  let sessions;
  try {
    sessions = (await jsonApi('/api/claude-code/sessions')).sessions || [];
  } catch (exc) {
    apiFailToast('Stop failed', exc);
    return;
  }
  const found = sessions.filter(function (s) { return ids.indexOf(s.session_id) !== -1; });
  if (!found.length) toast('That session has already ended', 'good');
  for (const session of found) await stopSession(session);
  // Read again whatever each stop answered: the mark says what still runs.
  refreshLiveNow();
  await readList();
}

async function togglePin(c) {
  const pinned = !c.pinned;
  try {
    await jsonApi('/api/team-os/sources/' + encodeURIComponent(shown.source) + '/skills/'
      + encodeURIComponent(shown.id) + '/conversations/pin', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ file: c.file, pinned: pinned }),
    });
  } catch (exc) {
    apiFailToast(pinned ? 'Could not pin' : 'Could not unpin', exc);
    return;
  }
  if (pinned) usage.track('team-os-convo.pin');
  toast(pinned ? 'Pinned to top' : 'Unpinned', 'good', { icon: 'pin' });
  await readList();
}

function rowMenuItems(c) {
  return [
    stopTargets(c).length ? {
      // Not `danger`: the menu would sink it below the others, and it leads.
      dataset: { item: 'teamos-history-stop-btn' }, glyph: 'octagon-x',
      label: 'Stop', ariaLabel: 'Stop ' + c.title,
      onTap: function () { stopRow(c); },
    } : {
      dataset: { item: 'teamos-history-resume-btn' }, glyph: 'rotate-ccw',
      label: 'Resume', ariaLabel: 'Resume ' + c.title,
      disabled: !c.resumable, hint: c.resumable ? '' : c.reason,
      onTap: function () { resumeRow(c); },
    },
    {
      dataset: { item: 'teamos-history-pin-btn' }, glyph: 'pin',
      label: c.pinned ? 'Unpin' : 'Pin to top',
      ariaLabel: (c.pinned ? 'Unpin ' : 'Pin to the top: ') + c.title,
      onTap: function () { togglePin(c); },
    },
    {
      dataset: { item: 'teamos-history-read-btn' }, glyph: 'book-open',
      label: 'Read', ariaLabel: 'Read ' + c.title,
      disabled: !c.path, hint: c.path ? '' : c.reason,
      onTap: function () { readConversation(c); },
    },
    {
      dataset: { item: 'teamos-history-rename-btn' }, glyph: 'pencil',
      label: 'Rename', ariaLabel: 'Rename ' + c.title,
      disabled: !c.path,
      onTap: function () { if (c.titleable) titleRow(c); else renameRow(captureFile(c)); },
    },
  ];
}

async function renameRow(file) {
  if (await renameLogFile(file, shown.source)) await readList();
}

// A conversation whose identity is proven takes a title, which the sessions on
// it take too. One without keeps the file rename (renameRow).
async function titleRow(c) {
  const skill = shown;
  const title = await promptDialog({
    title: 'Rename conversation',
    message: 'Leave empty to use its own topic again.',
    label: 'Name',
    action: 'Save',
    tone: 'primary',
    value: c.title,
    maxLength: 120,
  });
  if (title === null || title === c.title) return;
  try {
    const body = await terminalJsonApi('/api/team-os/sources/' + encodeURIComponent(skill.source) + '/skills/'
      + encodeURIComponent(skill.id) + '/conversations/rename', {
      method: 'POST', body: { file: c.file, title: title },
    });
    if (body.session_sync === 'failed') toast('Renamed, but an open session keeps its old name', 'warn');
    else toast('Renamed', 'good');
  } catch (exc) {
    apiFailToast('Could not rename', exc);
    return;
  }
  await readList();
}

// Swipe right: Stop for a running conversation, else Resume.
function leadingSwipe(c) {
  if (stopTargets(c).length) {
    return {
      label: 'Stop', glyph: 'octagon-x', tone: 'danger',
      onCommit: function () { stopRow(c); },
    };
  }
  return {
    label: 'Resume', glyph: 'rotate-ccw', tone: 'accent',
    disabled: !c.resumable, reason: c.reason,
    onCommit: function () { resumeRow(c); },
  };
}

function conversationRow(c) {
  const read = function () { readConversation(c); };
  const mark = liveMark(c);
  // The mark sits between the two buttons: a tap on it is a tap on the row.
  if (mark) mark.addEventListener('click', read);
  const row = actionRow({
    id: conversationId(c),
    className: 'teamos-history-item',
    title: c.title,
    meta: metaText(c),
    metaSplit: true,
    label: 'Read ' + c.title,
    // A tap reads; resuming spawns a session, so it is a menu or swipe choice, never a stray tap.
    onMain: read,
    trailing: mark,
    kebabClass: 'teamos-menu-anchor',
    kebabLabel: 'Conversation actions',
    swipe: {
      leading: leadingSwipe(c),
      trailing: {
        label: c.pinned ? 'Unpin' : 'Pin', glyph: 'pin', tone: 'neutral',
        onCommit: function () { togglePin(c); },
      },
    },
  });
  const menuEl = historyMenu.attach(conversationId(c), row.kebab, rowMenuItems(c));
  if (menuEl) menuEl.dataset.surface = 'team.history-menu';
  paintSelected(row.li);
  return row.li;
}

function groupHead(text, glyph) {
  const li = document.createElement('li');
  li.className = 'teamos-history-subhead';
  if (glyph) li.innerHTML = icon(glyph);
  li.append(text);
  return li;
}

// The rows in the server's order, the pinned ones grouped above the rest.
function listItems(rows) {
  const pinned = rows.filter(function (c) { return c.pinned; });
  if (!pinned.length) return rows.map(conversationRow);
  const rest = rows.filter(function (c) { return !c.pinned; });
  return [groupHead('Pinned', 'pin')].concat(
    pinned.map(conversationRow),
    rest.length ? [groupHead('Recent')] : [], rest.map(conversationRow));
}

function drawList(body, query) {
  const all = body.conversations || [];
  // A running conversation is under Live now, not listed here again. A search
  // keeps every match, each with its own status mark.
  const rows = query ? all : all.filter(function (c) { return !c.live_now; });
  const hidden = all.length - rows.length;
  const hiddenNote = hidden + (hidden === 1 ? ' running conversation is' : ' running conversations are')
    + ' under Live now.';
  if (!body.available) {
    setNotes(['This skill keeps no conversations folder, so there is no history to show.']);
    return;
  }
  if (!rows.length && hidden) {
    setNotes([hiddenNote]);
    return;
  }
  if (!rows.length) {
    setNotes([query
      ? 'No conversation matches “' + query + '”.'
      : 'No conversations are captured for this skill yet. Copilot sessions appear here once the capture pipeline has recorded them.']);
    return;
  }
  const items = listItems(rows);
  if (hidden) items.push(note(hiddenNote));
  if (body.truncated) {
    items.push(note('Showing ' + all.length + ' of ' + body.total + ' conversations; search narrows the rest.'));
  }
  sheet.list.replaceChildren.apply(sheet.list, items);
  historyMenu.endRender();
}

async function readList() {
  if (!shown) return;
  const seq = ++readSeq;
  const query = sheet.query.value.trim();
  try {
    const body = await jsonApi(listUrl(shown, query));
    if (seq !== readSeq || !shown) return;
    drawList(body, query);
  } catch (exc) {
    if (seq !== readSeq || !shown) return;
    logPollFailure('team-os history fetch failed', exc);
    setNotes([exc && exc.status === 403
      ? 'Conversation history is private-network-only (and passkey-gated). Open the launcher over your Tailscale/VPN URL on an enrolled device.'
      : 'Could not read the conversations: ' + ((exc && exc.message) || exc)]);
  }
}

function buildSheet() {
  const d = document.createElement('dialog');
  d.className = 'detail-dialog teamos-reader-sheet';
  d.dataset.trackView = 'sheet.team-os-history';
  // The id the app's UX surface map lists, stamped here because the sheet is built in code.
  d.dataset.surface = 'team.history-sheet';
  d.id = 'teamOsHistory';
  d.setAttribute('aria-labelledby', 'teamOsHistoryTitle');
  d.innerHTML = SHEET;
  document.body.appendChild(d);
  const parts = {
    dialog: d,
    title: d.querySelector('#teamOsHistoryTitle'),
    query: d.querySelector('input'),
    list: d.querySelector('.teamos-history-list'),
  };
  d.querySelectorAll('.detail-close, .detail-save-btn').forEach(function (b) {
    b.addEventListener('click', function () { d.close(); });
  });
  d.addEventListener('click', function (ev) {
    if (ev.target === d) d.close();
  });
  d.addEventListener('close', function () {
    shown = null;
    readSeq += 1;
    window.clearTimeout(searchTimer);
    setNotes([]);
  });
  parts.query.addEventListener('input', function () {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(readList, SEARCH_PAUSE_MS);
  });
  // A log read from here may be renamed or deleted in the document sheet on top.
  if (els.teamOsDoc) {
    els.teamOsDoc.addEventListener('close', function () {
      if (d.open) readList();
    });
  }
  return parts;
}

// Open the sheet for one skill. `resume(skill, conversation)` runs a resume,
// and answers true once it is done.
export function openHistory(skill, resume) {
  if (!sheet) sheet = buildSheet();
  onResume = function (s, c) {
    Promise.resolve(resume(s, c)).then(function (done) {
      if (done && sheet.dialog.open) sheet.dialog.close();
    });
  };
  shown = skill;
  sheet.title.textContent = skill.name + ' history';
  sheet.query.value = '';
  setNotes(['Reading conversations…']);
  if (!sheet.dialog.open) sheet.dialog.showModal();
  readList();
}
