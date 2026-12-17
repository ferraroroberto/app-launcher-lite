"""The lite `chief_ops.py email` verbs: work the owner's Outlook Inbox through folder-explorer.

folder-explorer owns every Outlook and email access on this PC; the chief reaches the Inbox
only through its service API (`/api/v1/mail/inbox`, over loopback HTTP), never through Outlook
code or a subprocess of its own. Inbox only, never the archive of filed mail.

  email inbox [--limit N]                  one `MAIL` line per Inbox mail, newest first
  email open <id> [--out-dir DIR]          the mail's text and attachments as local files
  email done <id> [--keep-copy --folder P] archive it; only on the owner's explicit ask for that mail

Every verb first reads the launcher's `GET /api/email/status` (Settings > Email) and, when
the switch is off or folder-explorer is not available, prints `EMAIL=off reason=...` and
exits 1 without calling folder-explorer. A call that gets no answer is never read as
"nothing there": `inbox` says `EMAIL=off`, and a `done` that may have run says
`DONE=unconfirmed`.

Mail text goes to stdout (the chief's chat) and to files under `--out-dir`, and nowhere else:
this module logs nothing, and what it prints from folder-explorer's own states is the state and
its plain-text reason, which the service API keeps free of mail content.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import re
import tempfile
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import lite_webapp

from . import launcher

# The reads are index-and-Outlook calls on the owner's PC; an archive runs a child that can
# wait on Outlook, so it gets the longer budget (the service API's own cap is above this).
READ_TIMEOUT = 60.0
ARCHIVE_TIMEOUT = 150.0
# Nothing in a one-line field (subject, reason) is allowed to run a terminal line off the screen.
_LINE_MAX = 300

_UNSAFE_NAME = re.compile(r'[\x00-\x1f<>:"/\\|?*]+')


def _line(value: object) -> str:
    """One printable line: whitespace folded, cut to `_LINE_MAX`."""
    return " ".join(str(value if value is not None else "").split())[:_LINE_MAX]


class EmailOff(Exception):
    """The Inbox cannot be reached right now; `reason` says why, in one line."""


def _off(reason: object) -> int:
    print(f"EMAIL=off reason={_line(reason)}")
    return 1


def _envelope(exc: urllib.error.HTTPError) -> Dict[str, Any]:
    """The JSON envelope an HTTP error carries, `{}` when its body is not one."""
    try:
        body = json.loads(exc.read().decode("utf-8", "replace"))
    except (OSError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


def _reason(envelope: Dict[str, Any], fallback: str) -> str:
    """folder-explorer's own words for why, else `fallback`; FastAPI's 422 `detail` is a list, not text."""
    text = envelope.get("reason")
    return _line(text) if isinstance(text, str) and text.strip() else fallback


def gate(base_url: str) -> str:
    """folder-explorer's base URL when the launcher says email is on and answering.

    Raises `EmailOff` for an off switch, an unavailable folder-explorer, or a status answer
    that is not the documented shape: nothing but `available` ever passes.
    """
    status = launcher._request(base_url, "/api/email/status", timeout=launcher.REQUEST_TIMEOUT)
    if not isinstance(status, dict) or not isinstance(status.get("state"), str):
        raise EmailOff("the launcher's email status was not readable")
    if status.get("enabled") is not True:
        raise EmailOff("the Email switch is off in Settings")
    if status["state"] != "available":
        raise EmailOff(f"{status['state']}: {_line(status.get('reason')) or 'no reason given'}")
    fe = status.get("base_url")
    if not isinstance(fe, str) or not fe:
        raise EmailOff("the launcher named no folder-explorer address")
    return fe


def _fe_json(fe: str, path: str, method: str = "GET", body: Optional[dict] = None,
             timeout: float = READ_TIMEOUT) -> Tuple[int, Dict[str, Any]]:
    """`(HTTP status, JSON envelope)` from folder-explorer; an error status still returns its envelope.

    Raises `EmailOff` when it cannot be reached, so a stopped folder-explorer is never an empty answer.
    """
    try:
        return 200, lite_webapp.request(fe, path, method=method, body=body, timeout=timeout)
    except urllib.error.HTTPError as exc:
        return exc.code, _envelope(exc)
    except (TimeoutError, urllib.error.URLError, OSError) as exc:
        raise EmailOff(f"folder-explorer did not answer ({type(exc).__name__})") from exc


def _read_state(status: int, envelope: Dict[str, Any]) -> Optional[str]:
    """None for an `ok` read, else the line a read that did not return mail is reported as."""
    if status == 200 and envelope.get("state") == "ok":
        return None
    state = envelope.get("state") if isinstance(envelope.get("state"), str) else f"http-{status}"
    return f"{state}: {_reason(envelope, 'folder-explorer gave no reason')}"


# ---- inbox ------------------------------------------------------------------

def cmd_inbox(args: argparse.Namespace) -> int:
    if not 1 <= args.limit <= 200:
        print("REFUSED=--limit must be between 1 and 200")
        return 1
    try:
        fe = gate(args.base_url)
        status, body = _fe_json(fe, f"/api/v1/mail/inbox?limit={args.limit}")
    except EmailOff as exc:
        return _off(exc)
    failure = _read_state(status, body)
    if failure:
        return _off(failure)
    mails = body.get("mails")
    if not isinstance(mails, list):
        return _off("folder-explorer's Inbox answer had no mail list")
    print(f"INBOX={len(mails)}" if mails else "INBOX=empty")
    for mail in mails:
        if not isinstance(mail, dict):
            continue
        print(f"MAIL id={mail.get('id')} date={_line(mail.get('date'))} from={_line(mail.get('sender'))} "
              f"attachments={mail.get('attachments', 0)} subject={_line(mail.get('subject'))}")
    skipped = body.get("skipped_no_message_id")
    if skipped:
        print(f"SKIPPED_NO_MESSAGE_ID={skipped}")
    return 0


# ---- open -------------------------------------------------------------------

def valid_id(value: str) -> bool:
    """True for an id folder-explorer issued: unpadded URL-safe base64, so it is also a safe path part."""
    if not value or len(value) > 512 or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return False
    try:
        base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError):
        return False
    return True


def safe_name(name: object, n: int) -> str:
    """A file name for attachment `n`: its own name with any path and reserved characters taken out."""
    base = _UNSAFE_NAME.sub("_", Path(str(name or "").replace("\\", "/")).name).strip(" .")
    return f"{n}-{base[:120]}" if base else f"{n}-attachment"


def default_out_dir() -> Path:
    return Path(tempfile.gettempdir()) / "app-launcher-lite-chief-email"


def _mail_text(mail: Dict[str, Any]) -> str:
    head = [f"From: {mail.get('sender', '')}", f"To: {mail.get('recipients', '')}",
            f"Date: {mail.get('date', '')}", f"Subject: {mail.get('subject', '')}"]
    return "\n".join(head) + "\n\n" + str(mail.get("body") or "") + "\n"


def _save_attachment(fe: str, mail_id: str, att: Dict[str, Any], folder: Path) -> Optional[str]:
    """Writes one attachment; None on success, else the line saying why it was not saved."""
    n = att.get("n")
    if not isinstance(n, int) or n < 1:
        return "no usable number"
    path = f"/api/v1/mail/inbox/{mail_id}/attachments/{n}"
    try:
        data = lite_webapp.request(fe, path, timeout=READ_TIMEOUT, raw=True)
    except urllib.error.HTTPError as exc:
        envelope = _envelope(exc)
        state = envelope.get("state") if isinstance(envelope.get("state"), str) else f"http-{exc.code}"
        return f"{state}: {_reason(envelope, 'folder-explorer gave no reason')}"
    except (TimeoutError, urllib.error.URLError, OSError) as exc:
        return f"folder-explorer did not answer ({type(exc).__name__})"
    target = folder / safe_name(att.get("name"), n)
    # runtime-write-exempt: the folder is the caller's scratch --out-dir (a temp folder by default), never a code folder
    target.write_bytes(data)
    print(f"ATTACHMENT n={n} type={_line(att.get('type'))} size={len(data)} path={target}")
    return None


def cmd_open(args: argparse.Namespace) -> int:
    if not valid_id(args.id):
        print("REFUSED=not a mail id from `email inbox`")
        return 1
    try:
        fe = gate(args.base_url)
        status, body = _fe_json(fe, f"/api/v1/mail/inbox/{args.id}")
    except EmailOff as exc:
        return _off(exc)
    failure = _read_state(status, body)
    mail = body.get("mail")
    if failure or not isinstance(mail, dict):
        return _off(failure or "folder-explorer's answer carried no mail")
    # The id is long and shares prefixes between mails, so the folder is named by its hash.
    mail_dir = hashlib.sha256(args.id.encode()).hexdigest()[:16]
    folder = (Path(args.out_dir) if args.out_dir else default_out_dir()) / mail_dir
    # runtime-write-exempt: the caller's scratch --out-dir (a temp folder by default), never a code folder
    folder.mkdir(parents=True, exist_ok=True)
    text = folder / "mail.txt"
    # runtime-write-exempt: inside the same scratch folder
    text.write_text(_mail_text(mail), encoding="utf-8")
    print(f"OPENED id={args.id} dir={folder}")
    print(f"TEXT={text}")
    if mail.get("body_truncated"):
        print("BODY_TRUNCATED=yes")
    failed = 0
    for att in mail.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        if att.get("inline"):
            # An embedded image (a signature logo) is part of the body, not a file sent along.
            print(f"ATTACHMENT n={att.get('n')} inline=yes not-saved")
            continue
        why = _save_attachment(fe, args.id, att, folder)
        if why:
            failed += 1
            print(f"ATTACHMENT_FAILED n={att.get('n')} reason={why}")
    return 1 if failed else 0


# ---- done -------------------------------------------------------------------

def cmd_done(args: argparse.Namespace) -> int:
    if not valid_id(args.id):
        print("REFUSED=not a mail id from `email inbox`")
        return 1
    if args.keep_copy and not args.folder:
        print("REFUSED=--keep-copy needs --folder, the email folder the copy is filed into")
        return 1
    if args.folder and not args.keep_copy:
        print("REFUSED=--folder only applies with --keep-copy")
        return 1
    body: Dict[str, Any] = {"keep_copy": bool(args.keep_copy)}
    if args.keep_copy:
        body["folder_path"] = args.folder
    try:
        fe = gate(args.base_url)
    except EmailOff as exc:
        return _off(exc)  # nothing was sent
    try:
        status, envelope = _fe_json(fe, f"/api/v1/mail/inbox/{args.id}/archive", method="POST",
                                    body=body, timeout=ARCHIVE_TIMEOUT)
    except EmailOff as exc:
        # The POST went out: with no answer the mail may be archived, so this is not "off".
        print(f"DONE=unconfirmed reason={_line(exc)}; run `email inbox` and look for the mail "
              "before asking again")
        return 1
    outcome = envelope.get("outcome")
    if status == 200 and outcome == "done" and envelope.get("acknowledged") is True:
        print(f"DONE=archived id={args.id} keep_copy={'yes' if args.keep_copy else 'no'}")
        return 0
    if envelope.get("acknowledged") is False or outcome == "error":
        print(f"DONE=unconfirmed outcome={_line(outcome)} code={_line(envelope.get('code'))} "
              f"reason={_reason(envelope, 'no reason given')}; run `email inbox` and look for the mail "
              "before asking again")
        return 1
    print(f"DONE=refused outcome={_line(outcome) or 'http-' + str(status)} code={_line(envelope.get('code'))} "
          f"reason={_reason(envelope, 'no reason given')}")
    return 1


def add_parser(sub: argparse._SubParsersAction) -> None:
    email = sub.add_parser("email", help="work the owner's Outlook Inbox through folder-explorer")
    verbs = email.add_subparsers(dest="email_cmd", required=True)

    ib = verbs.add_parser("inbox", help="list the Inbox, newest first: one MAIL line each")
    ib.add_argument("--limit", type=int, default=30, help="1 to 200 (default 30)")
    ib.set_defaults(func=cmd_inbox)

    op = verbs.add_parser("open", help="save one mail's text and attachments as local files")
    op.add_argument("id", help="the id from `email inbox`")
    op.add_argument("--out-dir", default=None, help="where the mail's folder goes (default: a temp folder)")
    op.set_defaults(func=cmd_open)

    dn = verbs.add_parser("done", help="archive one mail, only when the owner asked for that mail")
    dn.add_argument("id", help="the id from `email inbox`")
    dn.add_argument("--keep-copy", action="store_true", help="save a copy of the mail first")
    dn.add_argument("--folder", default=None, help="with --keep-copy: the email folder the copy is filed into")
    dn.set_defaults(func=cmd_done)

    for p in (ib, op, dn):
        p.add_argument("--base-url", default=launcher.DEFAULT_BASE_URL)
