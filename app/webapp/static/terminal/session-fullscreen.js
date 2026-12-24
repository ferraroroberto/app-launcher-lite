/* ⋮ Full screen: the session view takes the whole phone screen.
 *
 * On: `body.session-fullscreen` hides the tab pill and the installed app's
 * header band (styles/terminal.css), and the page asks the Fullscreen API to
 * hide the browser's own bars, as Settings › Full screen does. Off, or leaving
 * the session, puts both back. The vendored Settings switch keeps its own
 * per-device choice: while that choice is on, leaving here never drops the
 * page out of browser full screen.
 *
 * A browser without the API (iPhone Safari) still gets the class; a refused
 * request (no user gesture) is ignored, as the vendored binding ignores it.
 */

import { readFullscreen } from '../_vendored/shell/fullscreen/fullscreen.js';

const CLASS = 'session-fullscreen';
// The vendored binding's localStorage prefix, as lazy-views.js passes it.
const APP_PREFIX = 'app-launcher';

export function sessionFullscreenOn() {
  return document.body.classList.contains(CLASS);
}

function enterBrowserFullscreen() {
  const root = document.documentElement;
  if (!document.fullscreenEnabled || !root.requestFullscreen || document.fullscreenElement) return;
  Promise.resolve()
    .then(function () { return root.requestFullscreen({ navigationUI: 'hide' }); })
    .catch(function () {});
}

function leaveBrowserFullscreen() {
  if (!document.fullscreenElement || readFullscreen(APP_PREFIX)) return;
  Promise.resolve()
    .then(function () { return document.exitFullscreen(); })
    .catch(function () {});
}

export function exitSessionFullscreen() {
  if (!sessionFullscreenOn()) return;
  document.body.classList.remove(CLASS);
  leaveBrowserFullscreen();
}

export function toggleSessionFullscreen() {
  if (sessionFullscreenOn()) {
    exitSessionFullscreen();
    return;
  }
  document.body.classList.add(CLASS);
  enterBrowserFullscreen();
}
