/* The Board's words for a lane's remembered Pause: the card chip board.js
 * draws on every render, and the drawer's line and Pause-or-Continue choice
 * (board/drawer.js). Separate from the drawer so a card shows its chip
 * before the drawer's code has loaded.
 */

import { chip } from '../widgets/glance.js';

// A remembered Pause's states, as src/board/lane_steer.py names them: sent,
// then paused once the lane's turn ends; an unconfirmed or failed send keeps
// its delivery word instead.
export const PauseState = Object.freeze({
  SENT: 'sent',
  PAUSED: 'paused',
  UNCONFIRMED: 'unconfirmed',
  FAILED: 'failed',
});

// A remembered Pause, by its state: the card chip and the drawer's line.
const PAUSE_WORDS = {
  sent: { chip: 'pause sent', tone: 'accent', line: 'Pause sent. The lane stops at the end of its turn.' },
  paused: { chip: 'paused', tone: 'neutral', line: 'Paused. The lane waits for Continue or a message.' },
  unconfirmed: { chip: 'pause unconfirmed', tone: 'attention', line: 'Pause sent, but nothing confirmed the lane took it' },
  failed: { chip: 'pause failed', tone: 'danger', line: 'Pause not delivered' },
};

function pauseOf(card) {
  return (card && card.steer && card.steer.pause) || null;
}

// A Pause that never left is offered again; any other is answered by Continue.
export function offersContinue(card) {
  const pause = pauseOf(card);
  return !!pause && pause.state !== PauseState.FAILED;
}

export function steerChip(card) {
  const pause = pauseOf(card);
  const words = pause && PAUSE_WORDS[pause.state];
  return words ? chip(words.chip, words.tone, 'board-steer-chip') : null;
}

export function steerLine(card) {
  const pause = pauseOf(card);
  const words = pause && PAUSE_WORDS[pause.state];
  if (!words) return '';
  return pause.reason && pause.state !== PauseState.SENT && pause.state !== PauseState.PAUSED
    ? words.line + ': ' + pause.reason
    : words.line;
}
