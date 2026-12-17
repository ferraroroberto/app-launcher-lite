/* What the session overlay needs from a Board card to open it: kind picks
 * Terminal, agent picks Chat, label marks the chief. The drawer and the plan
 * card both open a session from a card, so the shape lives here once.
 */

import { sessionLabel } from '../board.js';

export function overlaySession(card) {
  return {
    session_id: card.session_id,
    name: sessionLabel(card),
    kind: card.kind,
    agent: card.agent,
    label: card.label,
    // The header's model pill paints on first open, before any poll.
    model: card.model,
    // Copy link falls back to this while the sessions list lacks the row.
    web_url: card.web_url,
  };
}
