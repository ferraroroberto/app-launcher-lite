/* Settings › Chief › How the chief works: the loop, the live values, and what
 * the chief asks about and never does.
 *
 * Every word and number comes from GET /api/config's `chief_explainer`, so this
 * module only lays it out; each save re-reads the config, which redraws it.
 */

import { revealInCard } from '../widgets/dom-utils.js';
import { icon } from '../_vendored/shell/icons/icons.js';

let openStep = '';

function element(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text) el.textContent = text;
  return el;
}

function button(text) {
  const b = element('button', 'button-ghost', text);
  b.type = 'button';
  return b;
}

function loopStrip(steps) {
  const list = element('ol', 'chief-strip');
  list.setAttribute('aria-label', "The chief's loop");
  const detail = element('p', 'field-help');
  detail.id = 'chiefLoopDetail';
  detail.setAttribute('aria-live', 'polite');
  const buttons = [];
  function show() {
    const step = steps.find(function (s) { return s.id === openStep; });
    detail.hidden = !step;
    detail.textContent = step ? step.text : '';
    buttons.forEach(function (b) {
      b.setAttribute('aria-expanded', b.dataset.step === openStep ? 'true' : 'false');
    });
  }
  steps.forEach(function (step, i) {
    const b = button(step.label);
    b.dataset.track = 'chief.explain-step';
    b.dataset.step = step.id;
    b.setAttribute('aria-controls', detail.id);
    b.addEventListener('click', function () {
      openStep = openStep === step.id ? '' : step.id;
      show();
    });
    buttons.push(b);
    const li = element('li');
    li.append(b);
    if (i < steps.length - 1) {
      li.insertAdjacentHTML('beforeend', icon('arrow-right', 'muted'));
    }
    list.append(li);
  });
  show();
  return [list, detail];
}

function nowRow(items) {
  const list = element('ul', 'chief-strip chief-now');
  list.setAttribute('aria-label', 'Right now');
  items.forEach(function (item) {
    const b = button(item.text);
    b.dataset.track = 'chief.explain-value';
    b.dataset.key = item.key;
    b.title = 'Go to this setting';
    b.addEventListener('click', function () { revealInCard(document.getElementById(item.setting)); });
    const li = element('li');
    li.append(b);
    list.append(li);
  });
  return list;
}

function titled(title, body) {
  return [element('h4', 'opt-group-title', title)].concat(body);
}

function lines(title, texts) {
  const list = element('ul', 'chief-fixed-rules');
  list.dataset.list = title;
  texts.forEach(function (text) { list.append(element('li', '', text)); });
  return titled(title, list);
}

export function renderChiefExplainer(explainer) {
  const host = document.getElementById('chiefExplainer');
  if (!host) return;
  if (!explainer) {
    host.replaceChildren(element('p', 'field-help', 'How the chief works right now is unknown.'));
    return;
  }
  host.replaceChildren.apply(host, [].concat(
    loopStrip(explainer.steps),
    titled('Right now', nowRow(explainer.now)),
    lines('Asks you when', explainer.asks),
    lines('Never does', explainer.never),
  ));
}
