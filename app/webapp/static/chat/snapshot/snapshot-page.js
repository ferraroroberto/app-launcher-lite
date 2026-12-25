/* Session snapshot, the saved document: one self-contained HTML file holding
 * the conversation as the Chat view draws it and as terminal text, behind a
 * header that links back to the session.
 *
 * The Chat view is drawn by the app's own renderer (transcript-render.js) and
 * styled by the rules of the page's own stylesheets that match it, so the file
 * looks like what was on screen. It carries no script: the view switch is two
 * radio buttons, folds are <details>, and a Content-Security-Policy refuses
 * every fetch the document could make.
 */

import { el } from '../../widgets/dom-utils.js';
import { appendEntries } from '../transcript/transcript-render.js';
import { fullStamp } from '../../shared/time-stamp.js';
import { foldGroups, itemOf } from '../automatic-fold.js';
import {
  CUT_NOTE, askStatus, conversationSpan, probeSelector, splitSelectors,
  terminalBlocks, themeSelector,
} from './snapshot-model.js';
import { safeUrl } from '../../_vendored/data/safe-link/safe-link.js';

const CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'";

// What the app's stylesheet cannot say: this is a page that scrolls, not an
// overlay filling a phone, and it has a header and a view switch of its own.
const PAGE_CSS = `
html, body { height: auto; min-height: 100%; overflow: auto; position: static; user-select: text; -webkit-user-select: text; }
body { box-sizing: border-box; max-width: 860px; margin: 0 auto; padding: 16px 12px 48px; }
/* The app fades its screen edges under the floating nav; a file has no nav. */
body::before, body::after { content: none !important; }
.snap-head { display: block; margin: 0 0 12px; }
.snap-head h1 { margin: 2px 0 8px; font-size: 1.25rem; line-height: 1.3; overflow-wrap: anywhere; }
.snap-head p { margin: 4px 0; font-size: var(--font-body-sm); color: var(--muted); overflow-wrap: anywhere; }
.snap-head a { color: var(--accent); display: inline-block; min-height: 44px; line-height: 44px; margin-right: 16px; }
.snap-radio { position: absolute; opacity: 0; pointer-events: none; }
.snap-switch { position: sticky; top: 0; z-index: 1; display: flex; gap: 4px; padding: 8px 0; background: var(--bg); }
.snap-switch label { flex: 1; display: flex; align-items: center; justify-content: center; min-height: 44px; border: 1px solid var(--line); border-radius: var(--radius-md); font-weight: 600; cursor: pointer; }
#snap-chat:checked ~ .snap-switch label[for="snap-chat"],
#snap-term:checked ~ .snap-switch label[for="snap-term"] { background: var(--accent-soft); border-color: var(--accent); }
#snap-chat:focus-visible ~ .snap-switch label[for="snap-chat"],
#snap-term:focus-visible ~ .snap-switch label[for="snap-term"] { outline: 2px solid var(--accent); }
#snap-chat:checked ~ .snap-term, #snap-term:checked ~ .chat-pane { display: none; }
.chat-pane, .transcript-body { display: block; flex: none; min-height: 0; overflow: visible; padding: 0; }
.snap-term { background: var(--term-bg); color: var(--term-fg); border: 1px solid var(--line); border-radius: var(--radius-md); padding: 12px; font-family: ui-monospace, SFMono-Regular, Consolas, Menlo, monospace; font-size: 0.8125rem; line-height: 1.45; }
.snap-line { display: flex; gap: 8px; margin: 0 0 12px; }
.snap-line:last-child { margin-bottom: 0; }
.snap-line pre { flex: 1; min-width: 0; margin: 0; font: inherit; white-space: pre-wrap; overflow-wrap: anywhere; }
.snap-line.snap-user { font-weight: 700; }
.snap-auto { list-style: none; }
.snap-auto summary { cursor: pointer; text-align: center; min-height: 44px; line-height: 44px; color: var(--muted); font-size: var(--font-body-sm); }
`;

// The controls that call the server or the clipboard have nothing to call in a
// file; what they leave behind is the text.
function stripControls(list) {
  list.querySelectorAll('.tr-turn-copy, .tr-prompt-fold, .md-quote-copy, .md-block-copy, .tr-ask-other, .tr-ask-files-wrap, .tr-ask-submit')
    .forEach(function (node) { node.remove(); });
  list.querySelectorAll('[data-track]').forEach(function (node) { node.removeAttribute('data-track'); });
  list.querySelectorAll('[data-surface]').forEach(function (node) { node.removeAttribute('data-surface'); });
  list.querySelectorAll('.tr-trunc').forEach(function (node) { node.textContent = CUT_NOTE; });
  // A file is read on a later day than it was made: "today" would turn false.
  list.querySelectorAll('time.tr-stamp').forEach(function (node) { node.textContent = fullStamp(node.dateTime); });
  list.querySelectorAll('.tr-ask-item').forEach(function (li) {
    li.querySelector('.tr-ask-status').textContent = askStatus(li._trAsk);
  });
}

// The pane's Hide automatic, without a script: each group of turns nobody
// typed goes inside a closed <details>.
function foldAutomatic(list) {
  const items = Array.from(list.children);
  foldGroups(items.map(itemOf)).forEach(function (group) {
    const li = el('li', 'snap-auto');
    const details = el('details');
    details.appendChild(el('summary', '',
      group.turns + ' automatic turn' + (group.turns === 1 ? '' : 's')));
    const inner = el('ol', 'transcript-list');
    list.insertBefore(li, items[group.start]);
    items.slice(group.start, group.end + 1).forEach(function (node) { inner.appendChild(node); });
    details.appendChild(inner);
    li.appendChild(details);
  });
}

function chatList(entries, opts) {
  const list = el('ol', 'transcript-list');
  list.id = 'transcriptList';
  appendEntries(list, entries, {
    agent: opts.agent, session: null, live: null, pending: false, edited: false,
    toolErrors: 'reported', sessionStart: function () { return null; },
  });
  stripControls(list);
  if (opts.hideAutomatic) foldAutomatic(list);
  return list;
}

function chatView(doc, entries, opts) {
  const pane = el('main', 'chat-pane');
  pane.id = 'chatPane';
  const body = el('div', 'transcript-body');
  body.id = 'transcriptBody';
  body.appendChild(doc.importNode(chatList(entries, opts), true));
  pane.appendChild(body);
  return pane;
}

function terminalView(entries) {
  const view = el('section', 'snap-term');
  view.setAttribute('aria-label', 'Terminal');
  terminalBlocks(entries).forEach(function (block) {
    const line = el('div', 'snap-line snap-' + block.who);
    line.appendChild(el('span', '', block.mark));
    line.appendChild(el('pre', '', block.text));
    view.appendChild(line);
  });
  return view;
}

function fmtDateTime(ms) {
  if (ms == null) return 'unknown';
  return new Intl.DateTimeFormat([], { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(ms));
}

function headerLink(href, text) {
  const a = el('a', '', text);
  a.href = safeUrl(href);
  a.rel = 'noopener noreferrer';
  return a;
}

// `meta`: repo, title, model, takenAt (ms), launcherLink, webLink, cut.
function header(entries, meta) {
  const head = el('header', 'snap-head');
  const span = conversationSpan(entries);
  head.appendChild(el('p', 'snap-repo', meta.repo));
  head.appendChild(el('h1', '', meta.title));
  head.appendChild(el('p', 'snap-taken', 'Snapshot taken ' + fmtDateTime(meta.takenAt)));
  head.appendChild(el('p', 'snap-span',
    'Conversation: ' + fmtDateTime(span.first) + ' to ' + fmtDateTime(span.last)));
  head.appendChild(el('p', 'snap-model', 'Model: ' + (meta.model || 'unknown')));
  const links = el('p', 'snap-links');
  links.appendChild(headerLink(meta.launcherLink, 'Open the session in App Launcher Lite'));
  if (meta.webLink) links.appendChild(headerLink(meta.webLink, 'Open the session on the web'));
  head.appendChild(links);
  head.appendChild(el('p', '',
    'Messages and replies only: tool calls and their output are left out. '
    + 'The Terminal view is rebuilt from the same transcript, not copied from the screen.'));
  if (meta.cut) {
    head.appendChild(el('p', 'snap-cut', meta.cut === 1
      ? '1 long message is cut short: its full text could not be read.'
      : meta.cut + ' long messages are cut short: their full text could not be read.'));
  }
  return head;
}

function viewSwitch(doc, startInTerminal) {
  const frag = doc.createDocumentFragment();
  const nav = el('nav', 'snap-switch');
  [['snap-chat', 'Chat', !startInTerminal], ['snap-term', 'Terminal', startInTerminal]].forEach(function (view) {
    const radio = el('input', 'snap-radio');
    radio.type = 'radio';
    radio.name = 'snap-view';
    radio.id = view[0];
    radio.setAttribute('aria-label', view[1]);
    if (view[2]) radio.setAttribute('checked', '');
    frag.appendChild(radio);
    const label = el('label', '', view[1]);
    label.htmlFor = view[0];
    nav.appendChild(label);
  });
  frag.appendChild(nav);
  return frag;
}

// The icons the content points at, copied out of the page's sprite.
function sprite(doc) {
  const svg = doc.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('style', 'display:none');
  const ids = new Set(Array.from(doc.querySelectorAll('use'), function (use) {
    return String(use.getAttribute('href') || '').slice(1);
  }));
  ids.forEach(function (id) {
    const symbol = id && document.getElementById(id);
    if (symbol) svg.appendChild(doc.importNode(symbol, true));
  });
  return svg;
}

function styleRule(rule, doc) {
  const body = rule.cssText.slice(rule.cssText.indexOf('{'));
  return splitSelectors(rule.selectorText).map(function (part) {
    const themed = themeSelector(part);
    try {
      if (!doc.querySelector(probeSelector(themed.selector))) return '';
    } catch (exc) {
      console.debug('snapshot keeps a selector it cannot test', themed.selector, exc);
    }
    const css = themed.selector + ' ' + body;
    return themed.scheme ? '@media (prefers-color-scheme: ' + themed.scheme + ') { ' + css + ' }' : css;
  }).filter(Boolean).join('\n');
}

function cssOf(rules, doc) {
  return Array.from(rules, function (rule) {
    if (rule instanceof CSSStyleRule) return styleRule(rule, doc);
    if (rule instanceof CSSMediaRule || rule instanceof CSSSupportsRule) {
      const inner = cssOf(rule.cssRules, doc);
      const head = rule.cssText.slice(0, rule.cssText.indexOf('{'));
      return inner ? head + '{\n' + inner + '\n}' : '';
    }
    // Fonts, imports and animations: nothing the still document needs.
    return '';
  }).filter(Boolean).join('\n');
}

// Every rule of the app's own stylesheets that matches something in `doc`.
function appCss(doc) {
  return Array.from(document.styleSheets)
    .filter(function (sheet) { return !sheet.href || sheet.href.indexOf(location.origin + '/') === 0; })
    .map(function (sheet) { return cssOf(sheet.cssRules, doc); })
    .join('\n');
}

// `entries` is the conversation (conversationEntries). `opts`: agent,
// hideAutomatic, startInTerminal, textSize, and `meta` for the header.
export function buildSnapshotHtml(entries, opts) {
  const doc = document.implementation.createHTMLDocument('');
  const root = doc.documentElement;
  root.lang = 'en';
  // A value no themed rule names: `:root[data-theme]` still matches.
  root.dataset.theme = 'auto';
  root.dataset.textsize = opts.textSize || 'default';
  doc.head.innerHTML = '';
  const charset = doc.createElement('meta');
  charset.setAttribute('charset', 'utf-8');
  const csp = doc.createElement('meta');
  csp.httpEquiv = 'Content-Security-Policy';
  csp.content = CSP;
  const viewport = doc.createElement('meta');
  viewport.name = 'viewport';
  viewport.content = 'width=device-width, initial-scale=1';
  const title = el('title', '', opts.meta.repo + ' — ' + opts.meta.title);
  doc.head.append(charset, csp, viewport, title);
  doc.body.appendChild(header(entries, opts.meta));
  doc.body.appendChild(viewSwitch(doc, opts.startInTerminal));
  doc.body.appendChild(chatView(doc, entries, opts));
  doc.body.appendChild(terminalView(entries));
  doc.body.appendChild(sprite(doc));
  const style = doc.createElement('style');
  style.textContent = appCss(doc) + '\n:root { color-scheme: light dark; }\n' + PAGE_CSS;
  doc.head.appendChild(style);
  return '<!doctype html>\n' + root.outerHTML;
}
