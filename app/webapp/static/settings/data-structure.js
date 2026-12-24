/* Settings > Data structure: how the app's own databases are built.
 *
 * The rows and the sheet are the vendored data-structure's (GET /api/schema:
 * structure only, never a row of data). Read when Settings opens, never polled.
 */

import { els, state } from '../state.js';
import { jsonApi, writeClipboard } from '../api.js';
import { initDataStructure } from '../_vendored/data/data-structure/data-structure.js';

export function wireDataStructure() {
  if (!els.dataStructure) return;
  const structure = initDataStructure(els.dataStructure, {
    fetchJson: function (url) { return jsonApi(url); },
    // The host puts the plain-http fallback inside the open sheet: the page
    // behind a modal is inert, so a copy made out there copies nothing.
    copyText: function (text) {
      return writeClipboard(text, { host: document.querySelector('.data-structure-sheet') });
    },
  });
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') structure.refresh();
  });
  // This code loads on first use: a visit already under way sent its event
  // before the listener above existed.
  if (state.tab === 'settings') structure.refresh();
}
