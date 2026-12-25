/* Whether dictation can start now, and how every mic button shows it.
 *
 * A mic always renders. When dictation cannot start it is greyed with the
 * reason, never hidden, so every message box and answer field keeps one shape.
 * The gate is `aria-disabled`, not `disabled`: a phone has no hover for a title,
 * and a disabled button fires no tap, so a tap here says the reason in a toast.
 *
 * The answer comes from the config the page read when it loaded, and a phone
 * keeps a page for days. A speech server that was still starting then, or a
 * switch turned on from another device, would leave every mic off until a
 * reload, so while dictation reads unavailable the config is read again when a
 * surface with a mic opens and when an off mic is tapped. Nothing polls.
 */

import { jsonApi, toast } from '../api.js';
import { state } from '../state.js';

export const MIC_TITLE = 'Dictate (voice to text)';
// A config read this recent is current enough for a surface that only opens.
const FRESH_MS = 30000;
// The server answers with its last hub lookup while a new one runs behind it,
// so an answer that still names no server is asked once more after this.
const SECOND_LOOK_MS = 3000;

// Why dictation cannot start, '' when it can.
export function dictationOffReason() {
  if (!window.MediaRecorder) return 'This browser cannot record audio';
  const s = state.config && state.config.speech;
  if (!s) return 'Dictation is unknown: the settings have not loaded';
  if (!s.enabled) return 'Dictation is off: turn it on in Settings > Speech to text';
  if (!s.endpoint || !s.endpoint.url) {
    return state.config.llm_hub_pending
      ? 'Dictation is unknown: still looking for a speech server'
      : 'No speech server found: check Settings > Speech to text';
  }
  return '';
}

// Draw one mic's availability. The accessible name stays the verb; the reason
// rides on the title. A mic that is recording or busy keeps its own state.
export function paintMic(button) {
  if (button.getAttribute('aria-pressed') === 'true' || button.getAttribute('aria-busy') === 'true') return;
  const reason = dictationOffReason();
  button.title = reason || MIC_TITLE;
  if (reason) button.setAttribute('aria-disabled', 'true');
  else button.removeAttribute('aria-disabled');
}

function paintMics() {
  document.querySelectorAll('[data-mic-gate]').forEach(paintMic);
}

// Bind a mic button to its dictation, drawn with its availability from now on.
export function wireMic(button, dictation) {
  button.dataset.micGate = '';
  button.setAttribute('aria-label', 'Dictate');
  paintMic(button);
  button.addEventListener('click', dictation.toggle);
}

// A take is about to start from `button`: true when dictation is off, with the
// reason said and the settings looked at again.
export function refuseTake(button) {
  const reason = button && 'micGate' in button.dataset ? dictationOffReason() : '';
  if (!reason) return false;
  toast(reason, 'error', { icon: 'mic' });
  recheckDictation(true);
  return true;
}

async function readSpeech() {
  const body = await jsonApi('/api/config');
  state.config = Object.assign({}, state.config, { speech: body.speech, llm_hub_pending: body.llm_hub_pending });
  state.configAt = Date.now();
  paintMics();
}

let checking = false;

// Read the speech settings again if they are why dictation is off. `asked` is a
// tap on an off mic: it always looks, and says so when dictation is back.
export async function recheckDictation(asked) {
  if (checking || !window.MediaRecorder || !dictationOffReason()) return;
  if (!asked && Date.now() - state.configAt < FRESH_MS) return;
  checking = true;
  try {
    await readSpeech();
    const s = state.config.speech;
    if (s && s.enabled && dictationOffReason()) {
      await new Promise(function (resolve) { setTimeout(resolve, SECOND_LOOK_MS); });
      await readSpeech();
    }
    const reason = dictationOffReason();
    console.info('[dictation] looked again: ' + (reason || 'available'));
    if (asked && !reason) toast('Dictation is available: tap the mic again', 'good', { icon: 'mic' });
  } catch (exc) {
    console.warn('[dictation] could not read the speech settings again', exc);
  } finally {
    checking = false;
  }
}
