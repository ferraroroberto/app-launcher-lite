/* A lazy import that failed: offer the reload instead of a module error.
 *
 * The server keeps one earlier build, so a page further behind gets a 404 for
 * a chunk it has not loaded yet. The prompt has the vendored build watch's
 * markup: the watch cannot be asked to raise it, and stays out of the first
 * load. It goes up only once the server confirms a newer build.
 */

import { icon } from '../_vendored/shell/icons/icons.js';

async function serverMovedOn() {
  try {
    const own = new URL(import.meta.url).searchParams.get('v');
    const res = await fetch('/api/version', { cache: 'no-store', credentials: 'same-origin' });
    const live = res.ok ? (await res.json()).asset_hash : null;
    // Unknown is not stale.
    return !!own && !!live && live !== 'missing' && live !== own;
  } catch (_) {
    return false;
  }
}

function showPrompt() {
  const shown = document.getElementById('buildPrompt');
  if (shown) {
    shown.hidden = false;
    return;
  }
  const root = document.createElement('div');
  root.id = 'buildPrompt';
  // `from-chunk` hides the watch's own copy if it raises one later.
  root.className = 'toast build-prompt from-chunk';
  root.dataset.surface = 'app.update-banner';
  root.setAttribute('role', 'status');
  root.innerHTML =
    '<span class="build-prompt-text">New version available</span>' +
    '<button data-track="build.reload" type="button" class="button-primary build-prompt-reload">Reload</button>' +
    '<button data-track="build.dismiss" type="button" class="icon-button build-prompt-dismiss" aria-label="Dismiss">' +
    icon('x') + '</button>';
  root.querySelector('.build-prompt-reload').addEventListener('click', function () { location.reload(); });
  root.querySelector('.build-prompt-dismiss').addEventListener('click', function () { root.hidden = true; });
  document.body.appendChild(root);
}

// The `.catch` of a lazy `import()`: always rejects, so the caller's own
// failure path still runs. api.js::apiFailToast stays quiet once the prompt is up.
export async function offerReload(exc) {
  if (await serverMovedOn()) {
    showPrompt();
    exc.reloadOffered = true;
    throw exc;
  }
  throw new Error('part of the page did not load; reload and try again');
}
