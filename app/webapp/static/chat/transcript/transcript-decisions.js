/* Chat pane question card: Copilot's `ask_user` call (split out of
 * session-transcript.js).
 *
 * session-transcript.js owns paging and live refresh, and
 * transcript-render.js the turn/run rendering the card sits beside; this
 * module owns everything about the card itself.
 *
 * `view` (the Chat pane's one open-session state, exported live from
 * session-transcript.js) is read and mutated here, never reassigned.
 *
 * The server forwards the call's form as `ask` ({message, fields}), how it
 * ended as `ask_outcome` and the picks as `ask_answers`, one per field
 * (src/transcript_flavors/ask_user_question.py). A form the card cannot represent arrives with no
 * fields and says where to answer it.
 *
 * Each field's Other row, with its own dictation mic and paperclip, is the Board
 * answer sheet's (board/answer-item.js), so both forms answer a question one way.
 * Copilot's form takes only text, so an attached file goes in as its path; a
 * number box has no paperclip, since a path is no number.
 *
 * The card is live only for the question the terminal is showing (the oldest one
 * of the current turn with no result, pendingQuestions), and only while that
 * holds at the moment of the tap. A later one of that turn says it is next and
 * goes live once the ones before it have their results. The server checks again
 * before it types a key.
 */

import { els } from '../../state.js';
import { apiFailToast, sessionRoute, toast } from '../../api.js';
import { terminalJsonApi } from '../../shell/webauthn.js';
import { icon } from '../../_vendored/shell/icons/icons.js';
import { askOption } from '../ask-option.js';
import { ANSWER_TEXT_MAX, dictationMics, otherRow } from '../../board/answer-item.js';
import { mountFieldFiles } from '../../board/answer-files.js';
import { uploadSessionFile } from '../../terminal/terminal-compose.js';
import { SENT_REFRESH_MS, liveAllowed, scheduleLive, view } from '../session-transcript.js';
import { tagKey } from './transcript-steps.js';
import { meta } from './transcript-text.js';

const ASK_NOT_WAITING = 'This question is no longer waiting for an answer';
// Each card's mics (answer-item.js dictationMics) and paperclips, by card. A
// live-refresh rebuild or a closed pane drops the card, and they go with it, so
// no recording or upload outlives the field it types into.
const inputs = new Map();

function cardInputs(li) {
  if (!inputs.has(li)) inputs.set(li, { mics: dictationMics(), files: [] });
  return inputs.get(li);
}

function cancelUploads(set) {
  set.files.forEach(function (f) { f.cancel(); });
}

// End the mics and uploads of every card no longer on the page: all of them
// once the pane has closed.
export function disposeQuestionInputs() {
  inputs.forEach(function (set, li) {
    if (li.isConnected) return;
    set.mics.dispose();
    cancelUploads(set);
    inputs.delete(li);
  });
}

function fieldFiles(li, f) {
  const button = el('button', 'icon-button tr-ask-attach');
  button.type = 'button';
  button.dataset.track = 'chat.ask-attach';
  const sid = view && view.session.session_id;
  const files = mountFieldFiles({
    button: button,
    label: f.title,
    upload: function (file, signal) { return uploadSessionFile(sid, file, signal); },
  });
  cardInputs(li).files.push(files);
  return files;
}

// The field takes any length; past the answer route's ceiling the count line
// says so and nothing is sent.
function fits(text) {
  return text.length <= ANSWER_TEXT_MAX;
}

export function isQuestion(e) {
  return !!e && e.kind === 'tool_call' && !!e.ask && !e.sidechain;
}

// The call's outcome: its paired result, or, when the call settled on an
// earlier tick than its result, a standalone tool_result carrying its id.
// null while nothing has come back.
function questionOutcome(e, entries) {
  const done = e.result != null ? e : (entries || []).find(function (x) {
    return x.kind === 'tool_result' && x.tool_use_id && x.tool_use_id === e.call_id;
  });
  if (!done) return null;
  return {
    outcome: done.ask_outcome || 'closed',
    answers: done.ask_answers || null,
    text: done === e ? done.result : done.text,
  };
}

function isBoxOnly(f) {
  return f.kind === 'text' || f.kind === 'number';
}

// A lone single-choice field: a tap answers it at once.
function isSimple(ask) {
  return ask.fields.length === 1 && ask.fields[0].kind === 'single';
}

function el(tag, className, text) {
  const n = document.createElement(tag);
  n.className = className;
  if (text != null) n.textContent = text;
  return n;
}

export function renderQuestion(e) {
  const ask = e.ask;
  const simple = isSimple(ask);
  const li = el('li', 'tr-ask-item');
  li.dataset.surface = 'chat.question-card';
  li._trAsk = e;
  if (e.call_id) li.dataset.callId = e.call_id;
  const card = el('div', 'tr-ask');
  tagKey(card, e, 'card');
  if (e.error === true) card.classList.add('tr-item-failed');
  const head = el('div', 'tr-ask-head');
  head.innerHTML = icon('messages-square');
  head.appendChild(meta('Agent asks', e.timestamp));
  if (e.error === true) head.appendChild(el('span', 'tr-fail-chip', 'failed'));
  card.appendChild(head);
  if (ask.message) card.appendChild(el('p', 'tr-ask-question tr-ask-message', ask.message));
  ask.fields.forEach(function (f, i) { card.appendChild(fieldSection(li, f, i, simple)); });
  const status = el('p', 'tr-ask-hint tr-ask-status');
  status.setAttribute('role', 'status');
  card.appendChild(status);
  if (!simple && ask.fields.length) {
    const submit = el('button', 'button-primary tr-ask-submit', ask.fields.length > 1 ? 'Submit answers' : 'Submit answer');
    submit.dataset.track = 'chat.ask-submit';
    submit.type = 'button';
    submit.hidden = true;
    submit.addEventListener('click', function () {
      const answers = draftAnswers(li);
      if (answers) submitAnswer(li, answers);
    });
    card.appendChild(submit);
  }
  li.appendChild(card);
  const out = questionOutcome(e, null);
  paintQuestion(li, out ? out.outcome : 'stale', out);
  return li;
}

// One field's section: its title chip, help text, options and text box.
function fieldSection(li, f, i, simple) {
  const sec = el('section', 'tr-ask-q');
  sec.dataset.q = String(i);
  sec.appendChild(el('span', 'tr-ask-header', f.title));
  if (f.description) sec.appendChild(el('p', 'tr-ask-hint', f.description));
  if (f.kind === 'multi') sec.appendChild(el('p', 'tr-ask-hint', 'Pick any number'));
  if (f.options.length) {
    const list = el('div', 'tr-ask-options');
    list.setAttribute('role', 'group');
    list.setAttribute('aria-label', f.title);
    f.options.forEach(function (label, oi) {
      const b = askOption({
        n: oi + 1, label: label, mark: true, track: 'chat.ask-option',
        onTap: function () { onOptionTap(li, i, oi + 1); },
      });
      b.dataset.n = String(oi + 1);
      b.disabled = true;
      list.appendChild(b);
    });
    sec.appendChild(list);
  }
  // The Board answer sheet's Other row (answer-item.js), one mic and paperclip
  // per field, each writing into its own field.
  const files = f.kind === 'number' ? null : fieldFiles(li, f);
  const other = otherRow({
    value: '',
    placeholder: isBoxOnly(f) ? (f.kind === 'number' ? 'Type a number' : 'Type an answer') : 'Or type an answer',
    ariaLabel: 'Type an answer to: ' + f.title,
    mic: cardInputs(li).mics.mic,
    files: files,
    multiline: true,
    onInput: function (input) { onTextInput(li, i, input.value); },
  });
  other.row.hidden = true;
  if (f.kind === 'number') other.input.inputMode = 'decimal';
  if (simple) other.row.appendChild(sendButton(li, other.input));
  other.input._trRecount = other.recount;
  sec.appendChild(other.row);
  sec.appendChild(other.count);
  if (files) sec.appendChild(files.extra);
  const typed = el('p', 'tr-ask-hint tr-ask-typed');
  typed.hidden = true;
  sec.appendChild(typed);
  return sec;
}

function sendButton(li, input) {
  const send = el('button', 'button-tint tr-ask-send', 'Send');
  send.dataset.track = 'chat.ask-send';
  send.type = 'button';
  send.disabled = true;
  const submit = function () {
    const t = input.value.trim();
    if (t && fits(t)) submitAnswer(li, [{ text: t }]);
  };
  send.addEventListener('click', submit);
  input.addEventListener('keydown', function (ev) {
    // A number box sends on Return; in the text field Return adds a line, as in
    // the composer.
    if (ev.key !== 'Enter' || !input.value.trim()) return;
    if (input.tagName === 'TEXTAREA' && !ev.ctrlKey && !ev.metaKey) return;
    ev.preventDefault();
    submit();
  });
  return send;
}

// The live card's in-progress answer, one {options, text} per field, kept on
// the view so a live-refresh rebuild of the card doesn't drop it. It starts
// from the form's own defaults, as the terminal's does; a lone single-choice
// field has no draft, since a tap sends.
function askDraft(li) {
  const e = li._trAsk;
  view.askDrafts = view.askDrafts || {};
  if (!view.askDrafts[e.call_id]) {
    const simple = isSimple(e.ask);
    view.askDrafts[e.call_id] = e.ask.fields.map(function (f) {
      const box = isBoxOnly(f);
      return { options: box || simple ? [] : f.default.slice(), text: box ? f.default : '' };
    });
  }
  return view.askDrafts[e.call_id];
}

// The draft as the route takes it, or null while a field still needs an
// answer. A text or number may stay empty beside other fields, as in the
// terminal.
function draftAnswers(li) {
  const fields = li._trAsk.ask.fields;
  const draft = askDraft(li);
  const out = [];
  for (let i = 0; i < fields.length; i++) {
    const text = draft[i].text.trim();
    if (!fits(text)) return null;
    if (isBoxOnly(fields[i])) {
      if (!text && fields.length === 1) return null;
      if (text && fields[i].kind === 'number' && !/^[+-]?\d+(\.\d+)?$/.test(text)) return null;
      out.push({ text: text });
      continue;
    }
    const a = {};
    if (draft[i].options.length) a.options = draft[i].options;
    if (text) a.text = text;
    if (!a.options && !a.text) return null;
    out.push(a);
  }
  return out;
}

function onOptionTap(li, i, n) {
  if (li.dataset.mode !== 'live' || !view) return;
  const ask = li._trAsk.ask;
  if (isSimple(ask)) {
    submitAnswer(li, [{ options: [n] }]);
    return;
  }
  const d = askDraft(li)[i];
  if (ask.fields[i].kind === 'multi') {
    d.options = d.options.indexOf(n) === -1
      ? d.options.concat(n) : d.options.filter(function (x) { return x !== n; });
  } else {
    d.options = [n];
    d.text = '';
  }
  paintDraft(li);
}

function onTextInput(li, i, value) {
  if (li.dataset.mode !== 'live' || !view) return;
  const d = askDraft(li)[i];
  d.text = value;
  // On a single choice the typed answer replaces the pick.
  if (li._trAsk.ask.fields[i].kind === 'single' && value.trim()) d.options = [];
  paintDraft(li);
}

// Reflect the draft on a live card: pressed options, typed text, the button.
function paintDraft(li) {
  const ask = li._trAsk.ask;
  const simple = isSimple(ask);
  const draft = askDraft(li);
  ask.fields.forEach(function (f, i) {
    const sec = li.querySelector('.tr-ask-q[data-q="' + i + '"]');
    if (!simple) {
      sec.querySelectorAll('.tr-ask-opt').forEach(function (b) {
        const on = draft[i].options.indexOf(Number(b.dataset.n)) !== -1;
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
    }
    const input = sec.querySelector('.tr-ask-input');
    if (input.value !== draft[i].text) {
      input.value = draft[i].text;
      input._trRecount();
    }
  });
  const send = li.querySelector('.tr-ask-send');
  if (send) send.disabled = !draft[0].text.trim() || !fits(draft[0].text.trim());
  const submit = li.querySelector('.tr-ask-submit');
  if (submit) submit.disabled = !draftAnswers(li);
}

const ASK_STATUS = {
  sent: 'Answer sent: waiting for the agent to take it',
  answered: 'Answered',
  declined: 'Declined: the agent went on without an answer',
  cancelled: 'Cancelled: no answer was given',
  closed: 'Not answered: the question was dismissed',
  stale: ASK_NOT_WAITING,
  next: 'Next: answer the question above first',
  terminal: 'This question can’t be shown as a card: answer it in the terminal',
  console: 'Answer it in the PC console: Chat can’t see a detached session’s screen',
};

function liveStatus(ask) {
  if (isSimple(ask)) return 'Tap an answer to send it to the agent';
  return ask.fields.length > 1 ? 'Answer each question, then submit' : 'Answer, then submit';
}

// Put one card into `mode`. Idempotent per mode, so the live tick can call
// it on every card without disturbing a half-made pick.
function paintQuestion(li, mode, out, statusText) {
  if (li.dataset.mode === mode && !statusText) return;
  li.dataset.mode = mode;
  const ask = li._trAsk.ask;
  const live = mode === 'live';
  const toggles = live && !isSimple(ask);
  const answers = mode === 'answered' ? out.answers : null;
  ask.fields.forEach(function (f, i) {
    const sec = li.querySelector('.tr-ask-q[data-q="' + i + '"]');
    const answer = (answers && answers[i]) || null;
    sec.querySelectorAll('.tr-ask-opt').forEach(function (b) {
      b.disabled = !live;
      // Pressed is a pick: the recorded answer, or the draft where a tap
      // selects rather than sends (paintDraft).
      const picked = !!answer && answer.picked.indexOf(Number(b.dataset.n)) !== -1;
      if (picked || toggles) b.setAttribute('aria-pressed', picked ? 'true' : 'false');
      else b.removeAttribute('aria-pressed');
    });
    sec.querySelector('.tr-ask-other').hidden = !live;
    const count = sec.querySelector('.tr-ask-count');
    count.hidden = !live || !count.textContent;
    const typed = sec.querySelector('.tr-ask-typed');
    let line = answer && answer.text ? 'Typed answer: “' + answer.text + '”' : '';
    if (answers && !answer) line = 'Left empty';
    typed.hidden = !line;
    typed.textContent = line;
  });
  const submit = li.querySelector('.tr-ask-submit');
  if (submit) submit.hidden = !live;
  let text = statusText || (live ? liveStatus(ask) : ASK_STATUS[mode] || ASK_STATUS.closed);
  // Answered, but the picks are not in what was read: the result's own words.
  if (mode === 'answered' && ask.fields.length && !answers) text = out.text || text;
  li.querySelector('.tr-ask-status').textContent = text;
  // A question no longer taking answers stops its recording and uploads; its
  // controls stay for a refused send that puts the card back to live.
  if (!live && inputs.has(li)) {
    inputs.get(li).mics.stop();
    cancelUploads(inputs.get(li));
  }
  if (live) paintDraft(li);
}

// The current turn's question calls still without a result, oldest first: the
// order the terminal asks them in. A turn or thinking after a call means the
// agent moved on. Another tool call does not: it is the same round's, run beside
// it.
function pendingQuestions() {
  const waiting = [];
  if (!view || view.ended || !view.entries) return waiting;
  const list = view.entries;
  for (let i = list.length - 1; i >= 0; i--) {
    const e = list[i];
    if (e.sidechain || e.kind === 'system' || e.kind === 'tool_result') continue;
    if (e.kind !== 'tool_call') break;
    if (isQuestion(e) && e.call_id && !questionOutcome(e, list)) waiting.unshift(e);
  }
  return waiting;
}

// The call id of the question the terminal is showing, or null.
function currentQuestionId() {
  const first = pendingQuestions()[0];
  return first ? first.call_id : null;
}

// Re-derive every card's mode from what is loaded: after a page load, a live
// tick, a Load older, and a send.
export function syncDecisionCards() {
  disposeQuestionInputs();
  if (!view) return;
  const waiting = pendingQuestions();
  const liveId = waiting.length ? waiting[0].call_id : null;
  els.transcriptList.querySelectorAll('.tr-ask-item').forEach(function (li) {
    const e = li._trAsk;
    const out = questionOutcome(e, view.entries);
    if (out) {
      if (view.askSent) delete view.askSent[e.call_id];
      paintQuestion(li, out.outcome, out);
      return;
    }
    const sent = view.askSent && view.askSent[e.call_id];
    if (sent) {
      paintQuestion(li, 'sent', null, sent === true ? null : sent);
      return;
    }
    if (view.askRefused && view.askRefused[e.call_id]) {
      paintQuestion(li, 'stale', null);
    } else if (!e.call_id || e.call_id !== liveId) {
      const queued = waiting.some(function (w) { return w.call_id === e.call_id; });
      paintQuestion(li, queued ? 'next' : 'stale', null);
    } else if (!e.ask.fields.length) paintQuestion(li, 'terminal', null);
    else paintQuestion(li, view.session.kind === 'remote' ? 'console' : 'live', null);
  });
}

// Send the answer. Re-checks "still the pending question" at the tap, since
// the live refresh can trail reality by a tick, then leaves the card locked in
// "sent" until the agent's result lands and closes it.
async function submitAnswer(li, answers) {
  if (!view || li.dataset.mode !== 'live') return;
  // A stopped dictation is still settling into its field: wait for it, as
  // the Board's Done does.
  if (cardInputs(li).mics.isBusy()) {
    toast('Still transcribing — wait for the transcript, then submit', 'error', { icon: 'mic' });
    return;
  }
  if (cardInputs(li).files.some(function (f) { return f.busy(); })) {
    toast('Still uploading — wait for the files, then submit', 'error', { icon: 'paperclip' });
    return;
  }
  const target = view;
  const id = li._trAsk.call_id;
  if (currentQuestionId() !== id) {
    toast(ASK_NOT_WAITING, 'error');
    syncDecisionCards();
    return;
  }
  target.askSent = target.askSent || {};
  target.askSent[id] = true;
  syncDecisionCards();
  try {
    await terminalJsonApi(
      sessionRoute(target.session.session_id, '/answer'),
      { method: 'POST', body: { tool_use_id: id, answers: answers } }
    );
  } catch (exc) {
    answerFailed(target, id, exc);
    if (view === target) syncDecisionCards();
    return;
  }
  toast('Answer sent', 'good', { icon: 'send-horizontal' });
  if (view !== target) return;
  window.clearTimeout(target.refreshTimer);
  target.refreshTimer = window.setTimeout(function () {
    if (view === target && liveAllowed()) scheduleLive(0);
  }, SENT_REFRESH_MS);
}

function answerFailed(target, id, exc) {
  const message = (exc && exc.message) || '';
  if (exc && exc.status === 502 && /partly sent/.test(message)) {
    // Some keys went in: the form is half filled, so the card must not offer a
    // retry that would type over it. It says where to look.
    target.askSent[id] = message;
    toast(message, 'error');
    return;
  }
  delete target.askSent[id];
  if (exc && exc.status === 409) {
    toast(message || ASK_NOT_WAITING, 'error');
    // Nothing was typed. Only a question that is over closes the card; any
    // other refusal can be tried again.
    if (message === ASK_NOT_WAITING) {
      target.askRefused = target.askRefused || {};
      target.askRefused[id] = true;
    }
    return;
  }
  apiFailToast('Answer failed', exc);
}
