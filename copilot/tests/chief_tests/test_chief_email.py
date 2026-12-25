"""`chief_ops.py email inbox | open | done` against a faked launcher and a faked folder-explorer.

One loopback server plays both: the launcher's `/api/email/status` and folder-explorer's
Inbox routes. Only fake mail is used, and every case asserts the mail text reaches nothing but
stdout and the files under `--out-dir`: not stderr, not the log.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Tuple, Union

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills" / "_lib"))

import chief_ops  # noqa: E402

# Fake mail: the marker lets a test prove it appeared nowhere but stdout and the saved files.
MARKER = "FAKE-MAIL-TEXT-7f3a"
MAIL_ID = "YUBleGFtcGxlLmludmFsaWQ"
INLINE_ID = "Yklubm9ib2R5QGV4YW1wbGUuaW52YWxpZA"

Route = Tuple[int, Union[Dict[str, Any], bytes]]


class FakeHost:
    """The launcher and folder-explorer on one loopback port; a route is `(status, body)`."""

    def __init__(self) -> None:
        self.routes: Dict[str, Any] = {}
        self.calls: list = []
        host = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def _answer(self, body_in: Any = None) -> None:
                host.calls.append((self.command, self.path, body_in))
                route = host.routes.get(self.path, (404, {"detail": "no route"}))
                status, body = route(body_in) if callable(route) else route
                raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream" if isinstance(body, bytes)
                                 else "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self._answer()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                self._answer(json.loads(self.rfile.read(length) or b"{}"))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def fe_paths(self) -> list:
        return [path for _m, path, _b in self.calls if path.startswith("/api/v1/")]


def closed_port_url() -> str:
    """A loopback address nothing listens on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}"


def _status(state: str = "available", enabled: bool = True, base_url: str = "", reason: Any = None) -> Route:
    return 200, {"enabled": enabled, "state": state, "reason": reason, "base_url": base_url or None}


def _ops(host: FakeHost, *argv: str) -> Tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = chief_ops.main(["email", *argv, "--base-url", host.url])
    return code, out.getvalue(), err.getvalue()


class EmailCase(unittest.TestCase):
    def setUp(self) -> None:
        self.host = FakeHost()
        self.addCleanup(self.host.close)
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.out_dir = Path(self.td.name)
        self.host.routes["/api/email/status"] = _status(base_url=self.host.url)

    def assertQuiet(self, err: str) -> None:
        """No mail text on stderr or in any log record."""
        self.assertNotIn(MARKER, err)


class GateTests(EmailCase):
    def _all_verbs_off(self, reason_part: str) -> None:
        for argv in (("inbox",), ("open", MAIL_ID), ("done", MAIL_ID)):
            code, out, _err = _ops(self.host, *argv)
            self.assertEqual(code, 1, argv)
            self.assertTrue(out.startswith("EMAIL=off reason="), out)
            self.assertIn(reason_part, out)
        self.assertEqual(self.host.fe_paths(), [], "a gated verb must never call folder-explorer")

    def test_switch_off(self) -> None:
        self.host.routes["/api/email/status"] = _status("off", enabled=False)
        self._all_verbs_off("switch is off")

    def test_folder_explorer_not_answering(self) -> None:
        self.host.routes["/api/email/status"] = _status("not-answering", reason="did not answer at :8453")
        self._all_verbs_off("not-answering: did not answer at :8453")

    def test_email_not_set_up_there(self) -> None:
        self.host.routes["/api/email/status"] = _status("not-set-up", reason="no email folders set")
        self._all_verbs_off("not-set-up: no email folders set")

    def test_a_status_that_is_not_the_documented_shape_never_passes(self) -> None:
        for body in ({}, {"enabled": True}, {"enabled": True, "state": 7}, []):
            self.host.routes["/api/email/status"] = (200, body)
            code, out, _err = _ops(self.host, "inbox")
            self.assertEqual((code, out.startswith("EMAIL=off")), (1, True), body)

    def test_available_without_an_address_is_not_available(self) -> None:
        self.host.routes["/api/email/status"] = _status("available", base_url="")
        code, out, _err = _ops(self.host, "inbox")
        self.assertEqual(code, 1)
        self.assertIn("named no folder-explorer address", out)

    def test_a_non_loopback_address_is_refused(self) -> None:
        self.host.routes["/api/email/status"] = _status(base_url="http://example.invalid:8453")
        code, out, _err = _ops(self.host, "inbox")
        self.assertEqual(code, 2, out)  # `main` reports the ValueError as ERROR, nothing was sent

    def test_the_launcher_down_is_its_own_state(self) -> None:
        code, out, _err = chief_ops_run("email", "inbox", "--base-url", closed_port_url())
        self.assertEqual(code, 2)
        self.assertTrue(out.startswith("UNREACHABLE="), out)


def chief_ops_run(*argv: str) -> Tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = chief_ops.main(list(argv))
    return code, out.getvalue(), err.getvalue()


MAILS = {"schema_version": 1, "state": "ok", "reason": None, "skipped_no_message_id": 1, "mails": [
    {"id": MAIL_ID, "message_id": "a@example.invalid", "date": "2026-03-03T08:00:00+01:00",
     "sender": "ana@example.com", "subject": f"Screenshot\n{MARKER}", "attachments": 1}]}


class InboxTests(EmailCase):
    def test_lists_one_line_per_mail(self) -> None:
        self.host.routes["/api/v1/mail/inbox?limit=30"] = (200, MAILS)
        code, out, err = _ops(self.host, "inbox")
        self.assertEqual(code, 0, out)
        lines = out.splitlines()
        self.assertEqual(lines[0], "INBOX=1")
        self.assertEqual(lines[1], f"MAIL id={MAIL_ID} date=2026-03-03T08:00:00+01:00 from=ana@example.com "
                                   f"attachments=1 subject=Screenshot {MARKER}")
        self.assertIn("SKIPPED_NO_MESSAGE_ID=1", lines)
        self.assertQuiet(err)

    def test_limit_rides_to_folder_explorer(self) -> None:
        self.host.routes["/api/v1/mail/inbox?limit=5"] = (200, {**MAILS, "mails": []})
        code, out, _err = _ops(self.host, "inbox", "--limit", "5")
        self.assertEqual((code, out.splitlines()[0]), (0, "INBOX=empty"))

    def test_limit_out_of_range_is_refused_before_any_call(self) -> None:
        code, out, _err = _ops(self.host, "inbox", "--limit", "0")
        self.assertEqual((code, out.startswith("REFUSED=")), (1, True))
        self.assertEqual(self.host.calls, [])

    def test_outlook_not_running_is_off_never_an_empty_inbox(self) -> None:
        self.host.routes["/api/v1/mail/inbox?limit=30"] = (
            503, {"state": "outlook-unavailable", "reason": "Outlook is not running", "mails": []})
        code, out, _err = _ops(self.host, "inbox")
        self.assertEqual(code, 1)
        self.assertEqual(out.strip(), "EMAIL=off reason=outlook-unavailable: Outlook is not running")

    def test_an_ok_answer_without_a_mail_list_is_not_an_empty_inbox(self) -> None:
        self.host.routes["/api/v1/mail/inbox?limit=30"] = (200, {"state": "ok"})
        code, out, _err = _ops(self.host, "inbox")
        self.assertEqual((code, out.startswith("EMAIL=off")), (1, True))

    def test_folder_explorer_stopped_after_the_status_read(self) -> None:
        self.host.routes["/api/email/status"] = _status(base_url=closed_port_url())
        code, out, _err = _ops(self.host, "inbox")
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("EMAIL=off reason=folder-explorer did not answer"), out)


MAIL = {"schema_version": 1, "state": "ok", "reason": None, "mail": {
    "id": MAIL_ID, "message_id": "a@example.invalid", "date": "2026-03-03T08:00:00+01:00",
    "sender": "ana@example.com", "recipients": "leo@example.org", "subject": "Screenshot",
    "body": f"Here it is. {MARKER}", "body_truncated": False, "attachments": [
        {"n": 1, "name": "..\\..\\evil:name.png", "type": "image/png", "size": 4, "inline": False},
        {"n": 2, "name": "logo.png", "type": "image/png", "size": 2, "inline": True}]}}


class OpenTests(EmailCase):
    def _open(self, *extra: str) -> Tuple[int, str, str]:
        return _ops(self.host, "open", MAIL_ID, "--out-dir", str(self.out_dir), *extra)

    def test_saves_text_and_attachments_and_skips_inline(self) -> None:
        self.host.routes[f"/api/v1/mail/inbox/{MAIL_ID}"] = (200, MAIL)
        self.host.routes[f"/api/v1/mail/inbox/{MAIL_ID}/attachments/1"] = (200, b"\x89PNG")
        code, out, err = self._open()
        self.assertEqual(code, 0, out)
        text = Path(next(line for line in out.splitlines() if line.startswith("TEXT=")).split("=", 1)[1])
        self.assertTrue(text.is_relative_to(self.out_dir))
        self.assertIn(f"Here it is. {MARKER}", text.read_text(encoding="utf-8"))
        saved = sorted(p.name for p in text.parent.iterdir())
        self.assertEqual(saved, ["1-evil_name.png", "mail.txt"])  # the path and reserved characters are gone
        self.assertEqual((text.parent / "1-evil_name.png").read_bytes(), b"\x89PNG")
        self.assertIn("ATTACHMENT n=2 inline=yes not-saved", out)
        self.assertNotIn("/attachments/2", " ".join(self.host.fe_paths()))
        self.assertQuiet(err)

    def test_an_attachment_over_the_cap_fails_the_verb_but_keeps_the_text(self) -> None:
        self.host.routes[f"/api/v1/mail/inbox/{MAIL_ID}"] = (200, MAIL)
        self.host.routes[f"/api/v1/mail/inbox/{MAIL_ID}/attachments/1"] = (
            413, {"state": "too-large", "reason": "over the 20 MB cap", "size": 30000000})
        code, out, _err = self._open()
        self.assertEqual(code, 1)
        self.assertIn("ATTACHMENT_FAILED n=1 reason=too-large: over the 20 MB cap", out)
        self.assertIn("TEXT=", out)

    def test_an_id_that_is_gone_is_reported_not_written(self) -> None:
        self.host.routes[f"/api/v1/mail/inbox/{MAIL_ID}"] = (
            404, {"state": "not-found", "reason": "no mail with that id is in the Inbox"})
        code, out, _err = self._open()
        self.assertEqual(code, 1)
        self.assertIn("not-found", out)
        self.assertEqual(list(self.out_dir.iterdir()), [])

    def test_a_bad_id_is_refused_before_any_call(self) -> None:
        for bad in ("../x", "a b", "", "x" * 600, "a/b"):
            code, out, _err = _ops(self.host, "open", bad, "--out-dir", str(self.out_dir))
            self.assertEqual((code, out.startswith("REFUSED=")), (1, True), bad)
        self.assertEqual(self.host.calls, [])


class DoneTests(EmailCase):
    ARCHIVE = f"/api/v1/mail/inbox/{MAIL_ID}/archive"

    def test_archives_without_a_copy_by_default(self) -> None:
        self.host.routes[self.ARCHIVE] = (200, {"outcome": "done", "code": None, "acknowledged": True,
                                                "confirmed": ["a@example.invalid"], "failed": []})
        code, out, err = _ops(self.host, "done", MAIL_ID)
        self.assertEqual(code, 0, out)
        self.assertEqual(out.strip(), f"DONE=archived id={MAIL_ID} keep_copy=no")
        posts = [(p, b) for m, p, b in self.host.calls if m == "POST"]
        self.assertEqual(posts, [(self.ARCHIVE, {"keep_copy": False})])
        self.assertQuiet(err)

    def test_keep_copy_sends_the_folder(self) -> None:
        self.host.routes[self.ARCHIVE] = (200, {"outcome": "done", "acknowledged": True})
        code, out, _err = _ops(self.host, "done", MAIL_ID, "--keep-copy", "--folder", "D:\\Mail\\Filed")
        self.assertEqual((code, out.strip()), (0, f"DONE=archived id={MAIL_ID} keep_copy=yes"))
        self.assertEqual([b for m, _p, b in self.host.calls if m == "POST"],
                         [{"keep_copy": True, "folder_path": "D:\\Mail\\Filed"}])

    def test_keep_copy_and_folder_go_together(self) -> None:
        for argv in (("--keep-copy",), ("--folder", "D:\\Mail")):
            code, out, _err = _ops(self.host, "done", MAIL_ID, *argv)
            self.assertEqual((code, out.startswith("REFUSED=")), (1, True), argv)
        self.assertEqual(self.host.calls, [])

    def test_never_runs_without_an_id(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            chief_ops.main(["email", "done", "--base-url", self.host.url])
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(self.host.calls, [])
        code, out, _err = _ops(self.host, "done", "not an id!")
        self.assertEqual((code, out.startswith("REFUSED=")), (1, True))
        self.assertEqual(self.host.fe_paths(), [])

    def test_a_mail_no_longer_in_the_inbox_is_refused(self) -> None:
        self.host.routes[self.ARCHIVE] = (404, {"outcome": "not-found", "code": "not_in_inbox",
                                                "reason": "the mail is not in the Inbox", "acknowledged": True})
        code, out, _err = _ops(self.host, "done", MAIL_ID)
        self.assertEqual(code, 1)
        self.assertIn("DONE=refused outcome=not-found code=not_in_inbox", out)

    def test_an_unacknowledged_archive_is_unconfirmed_never_refused(self) -> None:
        self.host.routes[self.ARCHIVE] = (504, {"outcome": "error", "code": "timeout", "acknowledged": False,
                                                "reason": "the archiver gave no answer"})
        code, out, _err = _ops(self.host, "done", MAIL_ID)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("DONE=unconfirmed outcome=error code=timeout"), out)
        self.assertIn("before asking again", out)

    def test_folder_explorer_gone_after_the_gate_is_unconfirmed_not_off(self) -> None:
        # The launcher still says available, so the POST goes out and nothing answers it.
        self.host.routes["/api/email/status"] = _status(base_url=closed_port_url())
        code, out, _err = _ops(self.host, "done", MAIL_ID)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("DONE=unconfirmed reason=folder-explorer did not answer"), out)
        self.assertNotIn("EMAIL=off", out)

    def test_a_200_that_is_not_done_is_not_archived(self) -> None:
        self.host.routes[self.ARCHIVE] = (200, {"outcome": "refused", "acknowledged": True, "code": "busy"})
        code, out, _err = _ops(self.host, "done", MAIL_ID)
        self.assertEqual((code, out.startswith("DONE=refused")), (1, True))


class NothingLogsMailTextTests(EmailCase):
    def test_no_log_record_carries_mail_text(self) -> None:
        self.host.routes["/api/v1/mail/inbox?limit=30"] = (200, MAILS)
        self.host.routes[f"/api/v1/mail/inbox/{MAIL_ID}"] = (200, MAIL)
        self.host.routes[f"/api/v1/mail/inbox/{MAIL_ID}/attachments/1"] = (200, b"x")
        records: list = []

        class Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record.getMessage())

        handler = Capture(level=logging.DEBUG)
        root = logging.getLogger()
        previous = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            _ops(self.host, "inbox")
            _ops(self.host, "open", MAIL_ID, "--out-dir", str(self.out_dir))
        finally:
            root.removeHandler(handler)
            root.setLevel(previous)
        self.assertEqual([r for r in records if MARKER in r], [])


if __name__ == "__main__":
    unittest.main()
