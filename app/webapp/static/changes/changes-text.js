/* The words the Changed files / Show diff panel draws: why a read failed, a
 * step's heading, the note trailing a row's folder. Pure text, no panel state.
 */

// Why a session's Changed files could not be read, in the panel's words.
export const SESSION_REASON = {
  no_transcript: 'No transcript for this session',
  unsupported_agent: 'Changed files is not available for this agent',
  session_not_found: 'This session has ended',
  session_host_unreachable: 'The session host is unreachable',
};

// Why the File view can't show a file, one sentence per reason.
export const FILE_REASON = {
  file_not_found: 'This session didn’t edit this file',
  deleted: 'This file is no longer on disk',
  not_text: 'Not a text file',
  read_failed: 'Couldn’t read this file',
};

// What the repo diff opened from a session says above its list: the list is the
// whole checkout, not only what this session edited.
export const REPO_DIFF_NOTE = 'The whole checkout, git’s view: it includes work from outside this session';

function tooLarge(size) {
  const kb = Math.ceil((size || 0) / 1024);
  return 'Too large to show here' + (kb ? ' (' + kb + ' KB)' : '') + '. The limit is 256 KB';
}

// The sentence for a file the File view can't show; Download toasts the same.
export function fileReasonText(res) {
  const why = res && res.reason;
  return why === 'too_large' ? tooLarge(res.size)
    : FILE_REASON[why] || SESSION_REASON[why] || 'Couldn’t read this file';
}

// "dir/name" → {dir, base}.
export function splitPath(path) {
  const slash = path.lastIndexOf('/');
  return slash >= 0
    ? { dir: path.slice(0, slash), base: path.slice(slash + 1) }
    : { dir: '', base: path };
}

// What trails a row's folder: where a renamed file came from, and the shell
// command a session's removal or move was read from.
export function rowNote(file) {
  const parts = [];
  if (file.old_path) parts.push('renamed from ' + file.old_path);
  if (file.via) parts.push('via ' + file.via);
  return parts.join(' · ');
}

// A step's heading: a shell command's removal or move names the command, as
// the fold read it off the transcript.
export function stepLabel(step, i, file) {
  const via = step.via ? ' via ' + step.via : '';
  if (step.deleted) return 'Deleted' + via;
  if (step.renamed_from) return 'Renamed from ' + step.renamed_from + via;
  return step.created ? 'Created' : 'Edit ' + (i + 1) + ' of ' + file.steps;
}
