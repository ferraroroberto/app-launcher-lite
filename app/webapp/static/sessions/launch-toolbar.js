/* The launch toolbar: the controls that shape the next agent launch. Code ›
 * Projects mounts it.
 *
 *   [preset picker ........]                     [trailing]
 *   Detached (switch)   Resume (switch)
 *
 *   Detached  launch in a console window on the PC, listed and killable here
 *             but with no phone terminal ('remote' mode).
 *   Resume    reopen the agent's own session picker, orthogonal to
 *             Detached: both on renders the picker in the console.
 *
 * Copilot's model is set in Settings; the only per-launch choice is a launch
 * preset (shared/launch-presets.js), a dropdown drawn first on the row when
 * the caller passes `presetKey` and a preset is offered. The two toggles are the vendored switch (accent when on,
 * design.md), each with its word beside it. The word is the switch's
 * <label>, so a tap on either toggles it. They are client-side state read at
 * launch time, never saved: a launch mode that survives a reload would
 * surprise the next tap. A caller with a picker or a trailing control gets a
 * top row for them (the picker fills it, the trailing control is pinned
 * right) and the switches sit on their own row below, so a phone's width
 * never reflows them: the same two rows whether or not a preset is offered.
 * A caller with neither gets the switches alone (Team OS).
 */

import { setSwitch, switchEl } from '../_vendored/controls/switch/switch.js';
import { el } from '../widgets/dom-utils.js';
import { activeLaunchPreset, mountLaunchPresets } from '../shared/launch-presets.js';

// One labelled switch: the visible word and the vendored track in one
// <label>, so the word is part of the tap target.
function labelledSwitch(spec) {
  const wrap = el('label', 'launch-switch');
  wrap.appendChild(el('span', 'launch-switch-label', spec.text));
  const sw = switchEl(false, {
    label: spec.label,
    onToggle: function (next, btn) { setSwitch(btn, next); },
  });
  sw.id = spec.id;
  sw.title = spec.title;
  // A tap on the switch is handled by the switch alone. Its click handler
  // rebuilds its insides, so a tap that landed on the knob (where the knob
  // sits once it is on) leaves a detached target, and WebKit's <label> then
  // reads the click as outside its control and clicks the switch again:
  // two toggles, no change. Cancelling the click stops the label's
  // re-dispatch; a tap on the word still reaches the switch through it.
  sw.addEventListener('click', function (ev) { ev.preventDefault(); });
  wrap.appendChild(sw);
  return { wrap: wrap, sw: sw };
}

// opts:
//   ids        { detached, resume } — element ids, so the surface keeps its
//              own stable hooks
//   detachedTitle / resumeTitle — each switch's hover hint
//   trailing   optional element pinned right on the top row (Code puts its git actions there)
//   presetKey  optional surface key: draws the launch-preset dropdown first on the row
// Returns { root, isDetached(), isResume(), preset() }; preset() is the
// launch preset in force, or null for Default.
export function mountLaunchToolbar(host, opts) {
  if (!host) return null;
  const ids = opts.ids;

  const root = el('div', 'launch-toolbar');
  const top = opts.presetKey || opts.trailing ? el('div', 'launch-toolbar-top') : null;
  const switches = el('div', 'launch-toolbar-switches');
  if (opts.presetKey) {
    const slot = el('span', 'launch-preset-slot');
    top.appendChild(slot);
    mountLaunchPresets(opts.presetKey, slot);
  }
  const detached = labelledSwitch({
    id: ids.detached, text: 'Detached', label: 'Launch detached', title: opts.detachedTitle,
  });
  const resume = labelledSwitch({
    id: ids.resume, text: 'Resume', label: 'Resume session', title: opts.resumeTitle,
  });
  switches.appendChild(detached.wrap);
  switches.appendChild(resume.wrap);
  if (opts.trailing) {
    opts.trailing.classList.add('launch-toolbar-trailing');
    top.appendChild(opts.trailing);
  }
  if (top) root.appendChild(top);
  root.appendChild(switches);
  host.replaceChildren(root);

  function on(sw) { return sw.getAttribute('aria-checked') === 'true'; }
  return {
    root: root,
    isDetached: function () { return on(detached.sw); },
    isResume: function () { return on(resume.sw); },
    preset: function () { return opts.presetKey ? activeLaunchPreset(opts.presetKey) : null; },
  };
}
