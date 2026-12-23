/* Stamp "the owner just looked" for the Board's journal card.
 *
 * The chat send, the drawer's reply box and the answer sheet each call
 * markLooked() after a message reached the chief. It imports only the API
 * layer, so those callers take no dependency on the card itself; the card
 * registers what to do once such a stamp landed (clear), and calls stampLook()
 * itself when it has been seen.
 */

import { terminalJsonApi } from '../shell/webauthn.js';

let afterLook = function () {};

export function onLooked(fn) { afterLook = fn; }

// A failed stamp changes nothing and says nothing: the card then keeps
// counting the entries it did before. Never throws, so a caller's send
// path is never failed by it.
export async function stampLook() {
  try {
    await terminalJsonApi('/api/board/chief/journal/looked', { method: 'POST' });
  } catch (_exc) {
    return false;
  }
  return true;
}

export async function markLooked() {
  if (await stampLook()) await afterLook();
}
