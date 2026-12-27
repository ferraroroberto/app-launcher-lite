/* Settings › Connections › Phone access: the QR code and address a phone
 * opens, and what each hostname points at.
 *
 * Read from GET /api/phone-access each time the sheet opens. A hostname that
 * points here is not a promise that the phone can connect, so no line says it
 * can; a lookup that failed reads "Not checked".
 */

import { copyText, jsonApi, logPollFailure } from '../api.js';
import { el } from '../widgets/dom-utils.js';

const VERDICTS = {
  here: ['Points here', 'accent'],
  stale: ['Points elsewhere', 'attention'],
  unknown: ['Not checked', ''],
};

function copyButton(url, what) {
  const btn = el('button', 'button-ghost', 'Copy');
  btn.type = 'button';
  btn.setAttribute('aria-label', 'Copy ' + what);
  btn.addEventListener('click', function () {
    copyText(url, 'Address', { host: document.getElementById('phoneSheet') });
  });
  return btn;
}

function line(label, value, extra) {
  const row = el('div', 'phone-row');
  if (label) row.appendChild(el('span', null, label));
  row.appendChild(el('code', null, value));
  if (extra) row.appendChild(extra);
  return row;
}

function note(text) {
  return el('p', 'field-help', text);
}

function group(title, nodes) {
  const box = el('div', 'opt-group');
  box.appendChild(el('h3', 'opt-group-title', title));
  nodes.forEach(function (n) { box.appendChild(n); });
  return box;
}

function codeBlock(data) {
  if (data.this_pc_only) return [note('This app answers on this PC only, so a phone cannot open it.')];
  if (!data.url) {
    return [note(data.adapters_read
      ? 'No active private or VPN address on this PC.'
      : "Couldn't read this PC's network adapters, and no address is known.")];
  }
  const img = el('img', 'phone-qr');
  img.alt = 'QR code for ' + data.url;
  img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(data.qr_svg);
  const copy = copyButton(data.url, data.url);
  copy.dataset.track = 'phone.copy-url';
  const out = [img, line('', data.url, copy),
    note('Scan with the phone camera. The code holds no password or token.')];
  if (!data.token_set) out.push(note('Other devices are refused until this app has a sign-in token.'));
  else if (!data.password_set) out.push(note('Set a password in Security so the phone can sign in.'));
  if (data.terminal_closed) {
    out.push(note('Terminals stay closed on this address until Terminal › Allow private network is on.'));
  }
  return out;
}

function hostnameBlock(host) {
  const [word, tone] = VERDICTS[host.verdict] || VERDICTS.unknown;
  const chip = el('span', 'chip', word);
  if (tone) chip.dataset.tone = tone;
  let copy = null;
  if (host.url) {
    copy = copyButton(host.url, host.url);
    copy.dataset.track = 'phone.copy-hostname';
  }
  const at = host.resolved.length ? 'Resolves to ' + host.resolved.join(', ') : 'The lookup gave no address';
  const foot = el('div', 'phone-row');
  foot.appendChild(chip);
  foot.appendChild(note(host.source + '. ' + at + '.'));
  const box = el('div', 'phone-host');
  box.appendChild(line('', host.name, copy));
  box.appendChild(foot);
  return box;
}

function draw(body, data) {
  const addresses = [data.address].concat(data.other_addresses).filter(Boolean);
  const nodes = codeBlock(data);
  if (addresses.length) {
    nodes.push(group('This PC’s addresses', addresses.map(function (a, i) {
      return line(i ? 'Also' : 'In use', a);
    })));
  }
  nodes.push(group('Hostnames', data.hostnames.length
    ? data.hostnames.map(hostnameBlock)
    : [note('No hostname is set. Add tailnet_host in config/config.json.')]));
  body.replaceChildren.apply(body, nodes);
}

async function load(body) {
  body.replaceChildren(note('Checking the address…'));
  try {
    draw(body, await jsonApi('/api/phone-access'));
  } catch (exc) {
    logPollFailure('phone access read failed', exc);
    body.replaceChildren(note('Not confirmed: the launcher did not answer.'));
  }
}

export function wirePhoneAccess() {
  const sheet = document.getElementById('phoneSheet');
  const body = document.getElementById('phoneBody');
  if (!sheet || !body) return;
  new MutationObserver(function () {
    if (sheet.open) load(body);
  }).observe(sheet, { attributes: true, attributeFilter: ['open'] });
}
