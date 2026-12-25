// Unit pin for the shared clipboard write: `writeText` when the page has it,
// the selected-textarea `execCommand` fallback when it is missing (plain http)
// or refuses, and a rejection when neither lands. Runs under plain Node;
// invoked by tests/unit/static_ui/test_write_clipboard.py.

import '../../js/_browser_stubs.mjs';
import assert from 'node:assert/strict';

const { writeClipboard } = await import('../../../app/webapp/static/api.js');

let copied;
let appended;
let focusedBack;

// A fake DOM just deep enough for the fallback: one textarea, one root.
function installDom({ execResult, execThrows = false, focusable = true }) {
  copied = [];
  appended = [];
  focusedBack = false;
  const previous = { focus: () => { focusedBack = true; } };
  const root = { appendChild: (node) => appended.push(node) };
  globalThis.document = {
    body: root,
    activeElement: previous,
    createElement: () => ({
      setAttribute() {},
      style: {},
      focus() { if (focusable) globalThis.document.activeElement = this; },
      select() {},
      setSelectionRange() {},
      remove() { this.removed = true; },
    }),
    execCommand: (cmd) => {
      assert.equal(cmd, 'copy');
      if (execThrows) throw new Error('denied');
      copied.push(appended[appended.length - 1].value);
      return execResult;
    },
  };
  return root;
}

function setClipboard(clipboard) {
  Object.defineProperty(globalThis, 'navigator', { value: { clipboard }, configurable: true });
}

// 1. writeText present and working: used, no fallback touched.
installDom({ execResult: true });
const written = [];
setClipboard({ writeText: async (t) => { written.push(t); } });
await writeClipboard('https');
assert.deepEqual(written, ['https']);
assert.equal(appended.length, 0);

// 2. No navigator.clipboard (plain http): the fallback copies the text.
installDom({ execResult: true });
setClipboard(undefined);
await writeClipboard('over http');
assert.deepEqual(copied, ['over http']);
assert.equal(appended[0].removed, true, 'the hidden textarea is removed');
assert.equal(focusedBack, true, 'focus returns to the element that had it');

// 3. writeText rejects (unfocused document): the fallback still copies.
installDom({ execResult: true });
setClipboard({ writeText: async () => { throw new Error('not focused'); } });
await writeClipboard('refused');
assert.deepEqual(copied, ['refused']);

// 4. A host inside an open modal dialog puts the textarea in the dialog, not <body>.
const inModal = [];
const modal = { appendChild: (node) => { inModal.push(node); appended.push(node); } };
installDom({ execResult: true });
setClipboard(undefined);
await writeClipboard('in a sheet', { host: { closest: () => modal } });
assert.deepEqual(copied, ['in a sheet']);
assert.equal(inModal.length, 1, 'the textarea sits inside the open dialog');

// 5. Neither path lands: rejects with the clipboard's own failure when it had
// one, and with a plain message when the page has no clipboard API at all.
installDom({ execResult: false });
setClipboard({ writeText: async () => { throw new Error('not focused'); } });
await assert.rejects(writeClipboard('x'), /not focused/);

installDom({ execResult: false });
setClipboard(undefined);
await assert.rejects(writeClipboard('x'), /the browser blocked the clipboard/);

installDom({ execThrows: true });
setClipboard(undefined);
await assert.rejects(writeClipboard('x'), /the browser blocked the clipboard/);

// 6. A textarea that cannot take focus (the page behind a modal) rejects, even
// though execCommand answers true there.
installDom({ execResult: true, focusable: false });
setClipboard(undefined);
await assert.rejects(writeClipboard('x'), /the browser blocked the clipboard/);
assert.deepEqual(copied, []);

console.log('OK');
