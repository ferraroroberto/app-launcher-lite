/* Team OS conversation history: one skill's captured conversations in a sheet,
 * searched by a text box, each row readable, renamable and (when Copilot still
 * keeps its session) resumable. The list is the server's reading of the skill's
 * conversations/ folder (app/webapp/routers/team_os_history.py); this file only
 * draws it and asks for the next read.
 *
 * Read opens the document sheet (team-os-content.js), which also owns the
 * log's Delete. Resume is handed to the tab's own launch (team-os.js) so it
 * follows the same model combo and Detached switch as every other launch.
 */

import { els } from '../state.js';
import { jsonApi, logPollFailure } from '../api.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { openFile, renameLogFile } from './team-os-content.js';

// A search that waits for the typing to pause: one read per pause, not per key.
const SEARCH_PAUSE_MS = 300;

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

// "2026-12-01 · archived · read only"
function metaText(c) {
  return [c.date, c.archived ? 'archived' : '', c.resumable ? '' : 'read only'].filter(Boolean).join(' · ');
}

function rowMenuItems(c) {
  const file = { path: c.path, name: c.file, category: 'conversations' };
  const skill = shown;
  return [
    {
      dataset: { item: 'teamos-history-resume-btn' }, glyph: 'rotate-ccw',
      label: 'Resume', ariaLabel: 'Resume ' + c.title,
      disabled: !c.resumable, hint: c.resumable ? '' : c.reason,
      onTap: function () { onResume(skill, c); },
    },
    {
      dataset: { item: 'teamos-history-read-btn' }, glyph: 'book-open',
      label: 'Read', ariaLabel: 'Read ' + c.title,
      disabled: !c.path, hint: c.path ? '' : c.reason,
      onTap: function () { openFile(file, skill.source); },
    },
    {
      dataset: { item: 'teamos-history-rename-btn' }, glyph: 'pencil',
      label: 'Rename', ariaLabel: 'Rename ' + c.title,
      disabled: !c.path,
      onTap: function () { renameRow(file); },
    },
  ];
}

async function renameRow(file) {
  if (await renameLogFile(file, shown.source)) await readList();
}

function conversationRow(c) {
  const row = actionRow({
    id: c.file,
    className: 'teamos-history-item',
    title: c.title,
    meta: metaText(c),
    label: 'Read ' + c.title,
    // A tap reads; resuming spawns a session, so it is a menu choice, never a stray tap.
    onMain: function () {
      if (c.path) openFile({ path: c.path, name: c.file, category: 'conversations' }, shown.source);
    },
    kebabClass: 'teamos-menu-anchor',
    kebabLabel: 'Conversation actions',
  });
  if (c.summary) {
    const line = document.createElement('span');
    line.className = 'action-row-meta teamos-history-summary';
    line.textContent = c.summary;
    row.title.parentNode.appendChild(line);
  }
  const menuEl = historyMenu.attach(c.file, row.kebab, rowMenuItems(c));
  if (menuEl) menuEl.dataset.surface = 'team.history-menu';
  return row.li;
}

function drawList(body, query) {
  const rows = body.conversations || [];
  if (!body.available) {
    setNotes(['This skill keeps no conversations folder, so there is no history to show.']);
    return;
  }
  if (!rows.length) {
    setNotes([query
      ? 'No conversation matches “' + query + '”.'
      : 'No conversations are captured for this skill yet. Copilot sessions appear here once the capture pipeline has recorded them.']);
    return;
  }
  const items = rows.map(conversationRow);
  if (body.truncated) {
    items.push(note('Showing the newest ' + (body.conversations || []).length + ' of ' + body.total + ' conversations; search narrows the rest.'));
  }
  historyMenu.endRender();
  sheet.list.replaceChildren.apply(sheet.list, items);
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
