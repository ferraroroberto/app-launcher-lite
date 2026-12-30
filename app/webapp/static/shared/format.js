/* Number, date and duration formatting shared across views. */

// Whole local calendar days between `date` and today: positive when `date`
// is in the past, negative when it is in the future, 0 for today. `date`'s
// own year/month/day are read as given (in local time) — the caller owns
// parsing an ISO string or epoch into that shape first. The one day-diff
// scan for every caller (jobs-agenda.js's `_dayOffset` among them), so none of
// them redoes this `new Date(y, m, d)` + "today at midnight" +
// `Math.round(diff / 86400000)` walk on its own.
export function calendarDaysFromToday(date) {
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  return Math.round((today - day) / 86400000);
}

// Past 24 h a whole-hours count reads as "11d 4h", not "268h"; below
// that it returns null so each caller keeps its own "Nh Nm" shape. Shared by
// fmtDuration's granular mode and jobs-row.js's formatDuration.
export function daysAndHours(hrs) {
  if (hrs < 24) return null;
  return Math.floor(hrs / 24) + 'd ' + (hrs % 24) + 'h';
}

// One duration formatter for the Board card's compact age chip and the
// Coding tab's Running-sessions elapsed time — same quantity, kept at
// the two granularities each surface has always used (compact chip: "3h";
// the denser sessions row: "3h 24m"), parametrised over the two input
// shapes: a pre-computed duration in seconds (`fromEpoch: false`, the
// default), or an epoch second diffed against now (`fromEpoch: true`).
// `granular: true` also switches sub-minute output from "now" to "Ns" and
// shows hours+minutes, rolling into "Nd Nh" past 24 h.
export function fmtDuration(value, opts) {
  const o = opts || {};
  let secs;
  if (o.fromEpoch) {
    if (!value) return '';
    secs = Math.max(0, Math.floor(Date.now() / 1000 - value));
  } else {
    if (value == null || isNaN(value)) return '';
    secs = value;
  }
  if (secs < 60) return o.granular ? secs + 's' : 'now';
  const mins = Math.floor(secs / 60);
  if (mins < 60) return mins + 'm';
  const hrs = Math.floor(mins / 60);
  if (o.granular) return daysAndHours(hrs) || hrs + 'h ' + (mins % 60) + 'm';
  if (secs < 86400) return hrs + 'h';
  return Math.floor(secs / 86400) + 'd';
}

// The one "how long ago" phrase: "just now" / "12 min ago" / "3 h ago" /
// "2 d ago" for an age in whole minutes (a negative age, a stamp slightly in
// the future, reads "just now"). Hours run to 48 before the count flips to
// days, so "26 h ago" stays readable instead of "1 d ago".
export function agoFromMinutes(min) {
  if (min < 1) return 'just now';
  if (min < 60) return min + ' min ago';
  const h = Math.floor(min / 60);
  if (h < 48) return h + ' h ago';
  return Math.floor(h / 24) + ' d ago';
}

// agoFromMinutes for an ISO timestamp, or '' for a time that can't be read.
// `now` (epoch ms) is injectable for the unit pin.
export function agoText(iso, now) {
  const t = Date.parse(iso || '');
  if (isNaN(t)) return '';
  return agoFromMinutes(Math.floor(((now === undefined ? Date.now() : now) - t) / 60000));
}

// agoFromMinutes for an age in seconds; null or NaN is unknown ('').
export function agoFromSeconds(seconds) {
  if (seconds == null || isNaN(seconds)) return '';
  return agoFromMinutes(Math.floor(Math.max(0, Math.round(seconds)) / 60));
}

// A byte count as "512 B" / "1.5 MB" / "12 KB": one decimal below 10 of a
// unit, none above. null for a count that is missing, negative or not finite,
// so the caller drops the part instead of printing an invented size.
export function formatBytes(bytes) {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return null;
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  const fixed = value >= 10 || index === 0 ? value.toFixed(0) : value.toFixed(1);
  return fixed + ' ' + units[index];
}

// "3 questions" / "1 question": the count with its noun agreed.
export function plural(n, one, many) {
  return n + ' ' + (n === 1 ? one : many);
}

// A share as a whole-percent string — shared by the usage sheet and the
// CPU/system-load sheet.
export function pctText(pct) {
  return Math.round(pct) + '%';
}

// AI credits as a Copilot session's label and card show them: one decimal,
// none from 100 up. The sheet passes `digits` 2 for the footer's own figure.
export function fmtCredits(value, digits) {
  if (typeof value !== 'number' || !isFinite(value)) return '';
  if (digits != null) return value.toFixed(digits);
  return value >= 100 ? String(Math.round(value)) : value.toFixed(1);
}

// Colour tier for a context-window percentage, shared by every surface that
// colours context. Low on purpose: a window is already heavy well before it is
// close to full. Usage meters are not context and do not use it.
export function contextTier(pct) {
  if (pct == null || isNaN(pct)) return 'muted';
  if (pct > 50) return 'danger';
  if (pct > 30) return 'warn';
  return 'good';
}

// The date on a Board card's second line: the clock for a stamp from
// today ("15:29"), day + short month for any other day ("14 Oct"), in the
// viewer's local time. GitHub stamps are UTC; the conversion is the browser's,
// never a server offset. '' for a value that can't be read, so the caller drops
// the part. `now` is injectable for the unit pin.
export function fmtCardStamp(value, now) {
  if (value == null || value === '') return '';
  const date = new Date(value);
  if (isNaN(date.getTime())) return '';
  const ref = now || new Date();
  const sameDay = date.getFullYear() === ref.getFullYear() &&
    date.getMonth() === ref.getMonth() && date.getDate() === ref.getDate();
  return sameDay
    ? new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false }).format(date)
    : new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short' }).format(date);
}

export function nameLabel(value) {
  return String(value || '').replace(/[-_]+/g, ' ').replace(/^./, function (c) {
    return c.toUpperCase();
  });
}

// A long descriptive line cut down to a short name: at most `max` characters,
// ending on a whole word, with no trailing punctuation or unclosed bracket and
// no ellipsis. Text already within `max` comes back unchanged, so a field
// pre-filled from it never starts out over its own maxLength.
export function fitTitle(text, max) {
  const s = String(text || '');
  if (s.length <= max) return s;
  let out = s.replace(/\s+/g, ' ').trim();
  if (out.length <= max) return out;
  // Back up to the last space so no word is cut; one long word is cut hard.
  if (out.charAt(max) !== ' ') {
    const space = out.lastIndexOf(' ', max);
    out = space > 0 ? out.slice(0, space) : out.slice(0, max);
  } else {
    out = out.slice(0, max);
  }
  for (;;) {
    out = out.replace(/[\s.,;:!?\-–—/]+$/, '');
    const open = [];
    for (let i = 0; i < out.length; i++) {
      const c = out.charAt(i);
      if ('([{'.indexOf(c) !== -1) open.push(i);
      else if (')]}'.indexOf(c) !== -1) open.pop();
    }
    if (!open.length) return out;
    out = out.slice(0, open[open.length - 1]);
  }
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

// "4 Nov" for a `YYYY-MM-DD` string (the year is added when it is not this
// year); '' for anything else, so a caller never shows an invented date.
export function shortDate(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ''));
  if (!m || Number(m[2]) < 1 || Number(m[2]) > 12) return '';
  const text = Number(m[3]) + ' ' + MONTHS[Number(m[2]) - 1];
  return Number(m[1]) === new Date().getFullYear() ? text : text + ' ' + m[1];
}

// Newest `YYYY-MM-DD` first, a blank or unreadable one after every dated one.
// Returns 0 on a tie so the caller's own tiebreak applies.
export function newestDateFirst(a, b) {
  const ok = function (d) { return /^\d{4}-\d{2}-\d{2}$/.test(String(d || '')) ? d : ''; };
  const da = ok(a);
  const db = ok(b);
  if (da === db) return 0;
  if (!da) return 1;
  if (!db) return -1;
  return da < db ? 1 : -1;
}
