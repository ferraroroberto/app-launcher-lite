/* Settings › Folders › Skill sources.
 *
 * The folders of skills the Team OS tab lists, one row each: its name, the
 * skills folder it reads and the working folder its sessions start in. An
 * install that never saved a list shows one row made from the Team OS folder;
 * adding a source saves that row with it, and removing the last saved source
 * returns to the Team OS folder alone.
 *
 * Every change posts the whole list to /api/config and the rows are redrawn
 * from the re-read config, so a refused entry never lingers. A refusal names
 * the field it is about and shows beside that field. Edit loads a row into the
 * same form, which then saves the changes in place.
 */

import { el } from '../widgets/dom-utils.js';
import { state } from '../state.js';
import { apiFailToast, jsonApi, toast } from '../api.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { ACTION_ROW_MENU } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { fetchConfig } from './claude-options.js';
import { fetchSkills } from '../shell/lazy-views.js';

const FIELDS = { label: 'skillSourceLabel', skills_dir: 'skillSourceSkillsDir', cwd: 'skillSourceCwd' };
const menu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });
// The id of the source the form is editing; '' while it adds one.
let editingId = '';

function field(id) {
  return document.getElementById(id);
}

function sources() {
  return ((state.config && state.config.skill_sources) || []).map(function (s) { return Object.assign({}, s); });
}

function showError(name, message) {
  const input = field(FIELDS[name]);
  if (!input) return;
  let note = field(FIELDS[name] + 'Error');
  if (!note && message) {
    note = el('p', 'field-error');
    note.id = FIELDS[name] + 'Error';
    note.setAttribute('role', 'alert');
    // Outside the rows' box: a line inside a label row would join its target.
    input.closest('.row-control-group').after(note);
    input.setAttribute('aria-describedby', note.id);
  }
  if (note) {
    note.textContent = message || '';
    note.hidden = !message;
  }
  if (message) input.setAttribute('aria-invalid', 'true');
  else input.removeAttribute('aria-invalid');
}

function clearErrors() {
  Object.keys(FIELDS).forEach(function (name) { showError(name, ''); });
}

function loadForm(source) {
  editingId = source ? source.id : '';
  clearErrors();
  field(FIELDS.label).value = source ? source.label : '';
  field(FIELDS.skills_dir).value = source ? source.skills_dir : '';
  field(FIELDS.cwd).value = source ? source.cwd : '';
  renderFormMode();
  if (source) field(FIELDS.label).focus();
}

function renderFormMode() {
  const editing = !!editingId;
  const add = field('skillSourceAdd');
  const max = (state.config && state.config.skill_sources_max) || 8;
  if (add) {
    add.textContent = editing ? 'Save source' : 'Add source';
    add.disabled = !editing && sources().length >= max;
  }
  const cancel = field('skillSourceCancel');
  if (cancel) cancel.hidden = !editing;
}

// Posts `rows` as the whole list. Resolves true once saved and the config
// re-read; a refusal shows beside its field, any other failure toasts.
async function save(rows, message) {
  try {
    await jsonApi('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ skill_sources: rows }),
    });
  } catch (exc) {
    const name = exc && exc.body && exc.body.field;
    if (exc && exc.status === 400 && name && FIELDS[name]) showError(name, exc.message);
    else if (exc && exc.status === 400) toast(exc.message, 'error');
    else apiFailToast('Skill sources not saved', exc);
    return false;
  }
  await fetchConfig().catch(function () {});
  fetchSkills().catch(function () {});
  toast(message, 'good');
  return true;
}

function renderRow(source, only) {
  const li = el('li');
  const text = el('span', 'outbox-root-path');
  text.append(el('strong', null, source.label));
  text.append(el('span', 'muted small skill-source-line', 'Skills: ' + source.skills_dir));
  text.append(el('span', 'muted small skill-source-line', 'Starts in: ' + source.cwd));
  const kebab = el('button', 'icon-button action-row-kebab');
  kebab.dataset.track = 'folders.skill-source-menu';
  kebab.type = 'button';
  kebab.title = 'Source actions';
  kebab.setAttribute('aria-label', 'Actions for ' + source.label);
  kebab.innerHTML = icon('ellipsis-vertical');
  const saved = !!(state.config && state.config.skill_sources_saved);
  const items = [{
    dataset: { item: 'skill-source-edit-item' }, glyph: 'pencil',
    label: 'Edit', ariaLabel: 'Edit ' + source.label,
    onTap: function () { loadForm(source); },
  }, {
    dataset: { item: 'skill-source-remove-item' }, glyph: 'trash-2', danger: true,
    label: 'Remove', ariaLabel: 'Remove ' + source.label,
    // The row made from the Team OS folder is not in the file: it goes when a list is saved without it.
    disabled: !saved && only,
    hint: !saved && only ? 'Set by the Team OS folder' : '',
    onTap: async function () {
      const rest = sources().filter(function (s) { return s.id !== source.id; });
      if (await save(rest, 'Skill source removed.') && editingId === source.id) loadForm(null);
    },
  }];
  const menuEl = menu.attach(source.id, kebab, items);
  if (menuEl) menuEl.dataset.surface = 'settings.skill-source-menu';
  li.append(text, kebab);
  return li;
}

// Redraw the list from the loaded config.
export function renderSkillSources() {
  const list = field('skillSourcesList');
  if (!list) return;
  const all = sources();
  list.replaceChildren(...all.map(function (s) { return renderRow(s, all.length === 1); }));
  menu.endRender();
  if (editingId && !all.some(function (s) { return s.id === editingId; })) editingId = '';
  renderFormMode();
}

export function wireSkillSources() {
  const add = field('skillSourceAdd');
  if (!add) return;
  Object.keys(FIELDS).forEach(function (name) {
    field(FIELDS[name]).addEventListener('input', function () { showError(name, ''); });
  });
  const cancel = field('skillSourceCancel');
  if (cancel) cancel.addEventListener('click', function () { loadForm(null); });
  let submitting = false;
  add.addEventListener('click', async function () {
    // A second tap before the first save lands would add the source twice.
    if (submitting) return;
    clearErrors();
    const entry = {
      label: field(FIELDS.label).value.trim(),
      skills_dir: field(FIELDS.skills_dir).value.trim(),
      cwd: field(FIELDS.cwd).value.trim(),
    };
    const missing = { label: 'Give the source a name.', skills_dir: 'Enter the skills folder.', cwd: 'Enter the working folder.' };
    const first = Object.keys(missing).find(function (name) { return !entry[name]; });
    if (first) {
      showError(first, missing[first]);
      field(FIELDS[first]).focus();
      return;
    }
    const editing = editingId;
    // A new source takes its id from the name on the server; an edit keeps its own.
    const rows = editing
      ? sources().map(function (s) { return s.id === editing ? Object.assign({ id: editing }, entry) : s; })
      : sources().concat(entry);
    submitting = true;
    let saved;
    try {
      saved = await save(rows, editing ? 'Skill source saved.' : 'Skill source added.');
    } finally {
      submitting = false;
    }
    if (saved) loadForm(null);
  });
}
