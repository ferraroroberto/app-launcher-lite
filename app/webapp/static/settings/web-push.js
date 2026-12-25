/* Settings > Notifications: web push for this device.
 *
 * Read when Settings opens, never polled. The browser decides whether this
 * device can receive push at all; the server decides whether this instance
 * sends (a worktree or the gate's webapp does not). Either "no" hides every
 * switch and shows the reason, so no switch looks on and does nothing. The
 * device switch subscribes through the service worker at /push-sw.js; the kind,
 * quiet and urgent switches are this device's own, saved server-side and honoured
 * there. A switch paints the server's answer, never an optimistic flip, and one
 * the server has not answered for reads UNKNOWN.
 *
 * The launcher is served over HTTPS with a certificate of its own, which a
 * browser may accept for the page (Proceed) yet still refuse for a service
 * worker. That refusal only shows when the worker is registered, so a failed
 * registration or subscription is kept in the status line, in the browser's
 * own words, instead of vanishing in a toast.
 */
import { apiFailToast, jsonApi, toast } from '../api.js';
import { setSwitch } from '../_vendored/controls/switch/switch.js';
import { usage } from '../shell/usage.js';
import { terminalJsonApi, terminalTokenAtHand } from '../shell/webauthn.js';

const SW_URL = '/push-sw.js';
// Longer than a worker takes to install on a slow phone, short enough that a stuck one is reported.
const ACTIVATE_WAIT_MS = 10000;

function el(id) { return document.getElementById(id); }

function kindRows() {
  return Array.prototype.slice.call(document.querySelectorAll('[data-web-push-kind]'));
}

function urgentRows() {
  return Array.prototype.slice.call(document.querySelectorAll('[data-web-push-urgent]'));
}

function showStatus(text) {
  const status = el('webPushStatus');
  if (!status) return;
  status.textContent = text || '';
  status.hidden = !text;
}

function isIos() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

function standalone() {
  return (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
    navigator.standalone === true;
}

// Why this browser cannot receive push, or '' when it can.
export function browserBlocker(env) {
  if (!env.secure) {
    return 'Notifications need a secure page, and this one was opened over ' +
      (env.protocol || 'an insecure connection').replace(':', '') + '. Open the launcher over HTTPS.';
  }
  if (env.ios && !env.standalone) {
    return 'On iPhone, add the app to the Home Screen and open it from there to get notifications.';
  }
  if (!env.push) return 'This browser cannot receive push notifications.';
  if (env.permission === 'denied') {
    return 'Notifications are blocked for this app; allow them in the browser or phone settings.';
  }
  return '';
}

function browserEnv() {
  return {
    secure: window.isSecureContext === true,
    protocol: window.location.protocol,
    ios: isIos(),
    standalone: standalone(),
    push: 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window,
    permission: 'Notification' in window ? Notification.permission : 'default',
  };
}

function keyBytes(b64url) {
  const pad = '='.repeat((4 - (b64url.length % 4)) % 4);
  const raw = atob((b64url + pad).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(raw, function (c) { return c.charCodeAt(0); });
}

const view = { server: null, sub: null, prefs: null, error: '' };

function paintSwitch(btn, value) {
  if (!btn) return;
  if (value === null) {
    setSwitch(btn, false);
    btn.setAttribute('aria-checked', 'mixed');
    btn.querySelector('.toggle-label').textContent = 'UNKNOWN';
  } else {
    setSwitch(btn, value);
  }
}

function render() {
  el('webPushHelp').hidden = false;
  const subscribed = !!view.sub;
  const known = subscribed && !!view.prefs;
  el('webPushGroup').hidden = false;
  el('webPushDeviceRow').hidden = false;
  paintSwitch(el('webPushDeviceToggle'), subscribed);
  kindRows().forEach(function (row) {
    row.hidden = !subscribed;
    paintSwitch(row.querySelector('.toggle'), known ? !!view.prefs.kinds[row.dataset.webPushKind] : null);
  });
  el('webPushQuietRow').hidden = !subscribed;
  if (known) {
    const q = view.prefs.quiet;
    el('webPushQuietLabel').textContent = 'Quiet ' + q.start + ' to ' + q.end;
  }
  paintSwitch(el('webPushQuietToggle'), known ? !!view.prefs.quiet.on : null);
  // An urgent switch means nothing while quiet hours are off, so it shows only while they are on.
  urgentRows().forEach(function (row) {
    row.hidden = !(known && view.prefs.quiet.on);
    paintSwitch(row.querySelector('.toggle'), known ? view.prefs.urgent.indexOf(row.dataset.webPushUrgent) >= 0 : null);
  });
  showStatus(view.error ? view.error : subscribed && !known ? 'Tap a switch to unlock with your passkey and see this device\'s choices.' : '');
}

// No switch can work here: the card goes (an empty card draws as a stray
// line) and only the reason shows.
function hideAll(reason) {
  el('webPushHelp').hidden = true;
  el('webPushGroup').hidden = true;
  el('webPushDeviceRow').hidden = true;
  kindRows().forEach(function (row) { row.hidden = true; });
  el('webPushQuietRow').hidden = true;
  urgentRows().forEach(function (row) { row.hidden = true; });
  showStatus(reason);
}

// The browser's own words for a refusal, so the reason shown is the real one.
function refusal(what, exc) {
  const detail = (exc && (exc.message || exc.name)) || 'no reason given';
  return what + ': ' + detail + '. A browser can accept this page over a self-signed certificate ' +
    'and still refuse notifications for it; open the launcher at an address with a trusted certificate.';
}

// register() resolves while the worker is still installing, and the Push API
// refuses to subscribe until one is active, so wait for it. The wait is bounded:
// a worker that never activates must say so rather than leave the switch hanging.
function whenActive(reg) {
  if (reg.active) return Promise.resolve(reg);
  return new Promise(function (resolve, reject) {
    const timer = setTimeout(function () {
      console.warn('web-push: the worker was still not active after ' + ACTIVATE_WAIT_MS + ' ms');
      reject(Object.assign(new Error('The notification worker did not start. Reload the page and try again.'), { blocked: true }));
    }, ACTIVATE_WAIT_MS);
    navigator.serviceWorker.ready.then(function (ready) {
      clearTimeout(timer);
      resolve(ready);
    });
  });
}

async function registration() {
  let reg;
  try {
    reg = await navigator.serviceWorker.register(SW_URL, { scope: '/' });
  } catch (exc) {
    console.warn('web-push: registering the worker failed', exc);
    throw Object.assign(new Error(refusal('This browser would not start the notification worker', exc)), { blocked: true });
  }
  return whenActive(reg);
}

async function loadPrefs() {
  const body = await terminalJsonApi('/api/web-push/device', { method: 'POST', body: { endpoint: view.sub.endpoint } });
  if (!body.subscribed) {
    // The server forgot this device (its subscription was dropped as gone):
    // subscribe again so the switches mean something.
    const again = await terminalJsonApi('/api/web-push/subscribe', { method: 'POST', body: { subscription: view.sub.toJSON() } });
    view.prefs = again.prefs;
  } else {
    view.prefs = body.prefs;
  }
}

export async function refreshWebPush() {
  if (!el('webPushGroup')) return;
  const blocker = browserBlocker(browserEnv());
  if (blocker) { hideAll(blocker); return; }
  try {
    view.server = await jsonApi('/api/web-push');
  } catch (exc) {
    hideAll('Notifications could not be checked: the launcher did not answer.');
    return;
  }
  if (!view.server.sends || !view.server.public_key) {
    hideAll('This copy of the launcher (' + (view.server.reason || 'not the installed one') +
      ') sends no notifications; subscribe from the installed app.');
    return;
  }
  try {
    // Only a subscribe registers the worker; opening Settings just looks.
    const reg = await navigator.serviceWorker.getRegistration('/');
    view.sub = reg ? await reg.pushManager.getSubscription() : null;
    view.prefs = null;
    if (view.sub && terminalTokenAtHand()) await loadPrefs();
  } catch (exc) {
    hideAll('Notifications could not be set up on this device: ' + ((exc && exc.message) || 'unknown error') + '.');
    return;
  }
  render();
}

async function subscribeDevice() {
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') {
    hideAll(browserBlocker(Object.assign(browserEnv(), { permission: 'denied' })));
    return;
  }
  const reg = await registration();
  let sub;
  try {
    sub = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: keyBytes(view.server.public_key),
    });
  } catch (exc) {
    console.warn('web-push: subscribing failed', exc);
    throw Object.assign(new Error(refusal('This browser could not subscribe to push', exc)), { blocked: true });
  }
  const body = await terminalJsonApi('/api/web-push/subscribe', { method: 'POST', body: { subscription: sub.toJSON() } });
  view.sub = sub;
  view.prefs = body.prefs;
  usage.track('push.subscribed');
  toast('Board notifications are on for this device.', 'good');
}

async function unsubscribeDevice() {
  const endpoint = view.sub.endpoint;
  await terminalJsonApi('/api/web-push/unsubscribe', { method: 'POST', body: { endpoint: endpoint } });
  usage.track('push.unsubscribed');
  await view.sub.unsubscribe();
  view.sub = null;
  view.prefs = null;
  toast('Board notifications are off for this device.', 'good');
}

async function onDevice() {
  view.error = '';
  try {
    if (view.sub) await unsubscribeDevice(); else await subscribeDevice();
  } catch (exc) {
    if (exc && exc.blocked) view.error = exc.message;
    else apiFailToast('Notifications change failed', exc);
  }
  render();
}

async function savePrefs(changes) {
  try {
    if (!view.prefs) {
      // The first tap unlocks: it reads the saved choices instead of guessing them.
      await loadPrefs();
    } else {
      const body = await terminalJsonApi('/api/web-push/prefs', {
        method: 'POST', body: Object.assign({ endpoint: view.sub.endpoint }, changes),
      });
      view.prefs = body.prefs;
    }
  } catch (exc) {
    apiFailToast('Notifications change failed', exc);
  }
  render();
}

export function wireWebPush() {
  if (!el('webPushGroup')) return;
  el('webPushDeviceToggle').addEventListener('click', onDevice);
  kindRows().forEach(function (row) {
    row.querySelector('.toggle').addEventListener('click', function () {
      const kind = row.dataset.webPushKind;
      const kinds = {};
      kinds[kind] = !(view.prefs && view.prefs.kinds[kind]);
      savePrefs({ kinds: kinds });
    });
  });
  el('webPushQuietToggle').addEventListener('click', function () {
    savePrefs({ quiet: { on: !(view.prefs && view.prefs.quiet.on) } });
  });
  urgentRows().forEach(function (row) {
    row.querySelector('.toggle').addEventListener('click', function () {
      const kind = row.dataset.webPushUrgent;
      // The server takes the whole set, so send it with this kind flipped.
      const held = view.prefs ? view.prefs.urgent : [];
      savePrefs({ urgent: held.indexOf(kind) >= 0 ? held.filter(function (k) { return k !== kind; }) : held.concat([kind]) });
    });
  });
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') refreshWebPush();
  });
}
