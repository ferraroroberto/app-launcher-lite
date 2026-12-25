"""Tests for the GitLab owner check and the lite drain intake (stdlib unittest).

Run:  python -m unittest discover -s tests -v

`owner_check/github.py` is lite's GitLab seam behind the verbatim owner-check
CLI; `_glab` is replaced by a scripted fake, so no network is touched.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills" / "_lib"))
sys.path.insert(0, str(REPO / "hooks"))

import chief_guard  # noqa: E402
import gitlab_namespace  # noqa: E402
from owner_check import block, cli  # noqa: E402
from owner_check import github as forge  # noqa: E402

from chief import drain  # noqa: E402


def setUpModule() -> None:
    """The namespace comes from the live launcher; pin it so no test reads the real one."""
    for patcher in (mock.patch.object(gitlab_namespace, "from_config", return_value=("example-org", "")),
                    mock.patch.object(gitlab_namespace, "resolve_host", return_value="gitlab.com")):
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


class FakeGlab:
    """Answers glab argv by prefix; records every call."""

    def __init__(self, answers: dict) -> None:
        self.answers = answers
        self.calls: list = []

    def __call__(self, args) -> str:
        self.calls.append(list(args))
        for key, value in self.answers.items():
            if " ".join(args).startswith(key):
                if isinstance(value, Exception):
                    raise value
                return value if isinstance(value, str) else json.dumps(value)
        raise forge.GhError(f"unscripted: {' '.join(args)}")


def _issue(labels) -> dict:
    return {"iid": 5, "title": "T", "description": "body", "state": "opened",
            "web_url": "https://gitlab.com/example-org/demo/-/issues/5", "labels": labels}


BLOCK = "\n".join([block.MARKER, "**Owner check: before start**", "", "- kind: before-start",
                   "- reason: needs a token", "- try: create it", "- since: 2026-11-17"])


class ForgeTests(unittest.TestCase):
    def test_scope_is_opt_in_and_read_back_plain(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            toml = Path(td) / ".fleet.toml"
            self.assertEqual(forge.label_scope(toml), "")
            toml.write_text('[owner_check]\nlabel_scope = "owner"\n', encoding="utf-8")
            self.assertEqual(forge.label_scope(toml), "owner")
        with mock.patch.object(forge, "label_scope", return_value="owner"):
            self.assertEqual(forge.forge_label("needs-owner"), "owner::needs-owner")
        self.assertEqual(forge.plain_label("owner::needs-owner"), "needs-owner")
        self.assertEqual(forge.plain_label("priority::high"), "priority::high")

    def test_the_seam_roots_at_the_checkout_holding_copilot(self) -> None:
        # The opt-in scope is read from that checkout's .fleet.toml, and the fleet
        # the Board lists is that checkout's siblings.
        self.assertEqual(forge.REPO_ROOT, REPO.parent)
        self.assertTrue((forge.REPO_ROOT / ".fleet.toml").is_file())

    def test_fetch_issue_maps_gitlab_to_the_callers_shape(self) -> None:
        fake = FakeGlab({"issue view": _issue(["owner::needs-owner", "bug"]),
                         "api projects/example-org%2Fdemo/issues/5/closed_by": [{"web_url": "mr-url"}],
                         "api --paginate projects/example-org%2Fdemo/issues/5/notes": [
                             {"body": "hi", "system": False}, {"body": "label added", "system": True}]})
        with mock.patch.object(forge, "_glab", fake):
            issue = forge.fetch_issue("demo", 5)
        self.assertEqual(issue["labels"], ["needs-owner", "bug"])
        self.assertEqual((issue["state"], issue["comments"], issue["prs"]), ("OPEN", ["hi"], ["mr-url"]))

    def test_mark_writes_the_scoped_label_after_the_note(self) -> None:
        fake = FakeGlab({"label create": forge.GhError("Label already exists"), "issue note": "", "issue update": ""})
        with mock.patch.object(forge, "_glab", fake), mock.patch.object(forge, "label_scope", return_value="owner"):
            self.assertEqual(forge.mark("demo", 5, block.BEFORE_START, BLOCK), "needs-owner")
        self.assertEqual([c[1] for c in fake.calls], ["create", "note", "update"])
        self.assertEqual(fake.calls[2][-2:], ["--label", "owner::needs-owner"])

    def test_cli_gate_blocks_and_unknowns(self) -> None:
        fake = FakeGlab({"issue view": _issue(["needs-owner"]), "api projects/example-org%2Fdemo/issues/5/closed_by": [],
                         "api --paginate projects/example-org%2Fdemo/issues/5/notes": [{"body": BLOCK}]})
        out = io.StringIO()
        with mock.patch.object(forge, "_glab", fake), contextlib.redirect_stdout(out):
            code = cli.main(["gate", "demo#5"])
        self.assertNotEqual(code, 0)
        self.assertIn("OWNER_GATE=blocked", out.getvalue())
        out = io.StringIO()
        with mock.patch.object(forge, "_glab", FakeGlab({"issue view": forge.GhError("glab not installed")})), \
                contextlib.redirect_stdout(out):
            cli.main(["gate", "demo#5"])
        self.assertIn("OWNER_GATE=unknown", out.getvalue())

    def test_list_reports_a_failing_repo_as_unknown(self) -> None:
        fake = FakeGlab({"issue list": forge.GhError("401 unauthorized")})
        with mock.patch.object(forge, "_glab", fake):
            result = forge.list_items(["demo"])
        self.assertEqual(result, {"items": [], "unknown": [{"repo": "demo", "reason": "401 unauthorized"}]})

    def test_list_carries_the_exact_step_and_merges_only_the_same_one(self) -> None:
        items = []
        for number, command in ((5, "make a"), (6, "make a"), (7, "make b"), (8, "")):
            note = BLOCK + (f"\n- run: terminal: `{command}`\n- expect: a token is listed" if command else "")
            row = {"number": number, "comments": [{"body": note}]}
            items.append(forge._item("demo", row, block.BEFORE_START))
        self.assertEqual((items[0]["run"], items[0]["expect"]),
                         ([{"where": "terminal", "text": "make a"}], "a token is listed"))
        self.assertEqual((items[3]["run"], items[3]["expect"]), ([], ""))
        merged = forge.merge_same_try(items)
        self.assertEqual([(it["number"], it.get("merged")) for it in merged],
                         [(5, ["demo#6"]), (7, None), (8, None)])

    def test_merge_requests_are_never_issues_on_gitlab(self) -> None:
        self.assertFalse(forge.is_pull_request("demo", 5))
        self.assertEqual(forge.pr_url("demo", 7), "https://gitlab.com/example-org/demo/-/merge_requests/7")


STEP = ["--run", "terminal: <root>\\demo\\tray.bat --restart", "--expect", "the tray icon comes back"]
API = "projects/example-org%2Fdemo"


def _forge(labels, notes=(), mrs=(), **answers) -> FakeGlab:
    """Issue 5 with these labels, note bodies and closing merge requests; `answers` override."""
    row = _issue(list(labels))
    return FakeGlab({
        **answers,
        **{f"issue list --repo example-org/demo --all --label {label}": [row] for label in labels},
        "issue list": [],
        "issue view": row,
        f"api {API}/issues/5/closed_by": [{"web_url": url} for url in mrs],
        f"api --paginate {API}/issues/5/notes": [{"body": text} for text in notes],
        "issue note": "", "issue update": "", "label create": "",
    })


def _cli(argv, fake) -> tuple:
    out = io.StringIO()
    with mock.patch.object(forge, "_glab", fake), contextlib.redirect_stdout(out):
        code = cli.main(argv)
    return code, out.getvalue()


def _posted(fake) -> list:
    return [call[-1] for call in fake.calls if call[:2] == ["issue", "note"]]


def _list(fake) -> tuple:
    code, out = _cli(["list", "--repo", "demo", "--json"], fake)
    return code, {item["kind"]: item for item in json.loads(out)["items"]}


class StatefulGlab(FakeGlab):
    """A posted note is there on the next read of issue 5."""

    def __call__(self, args) -> str:
        out = super().__call__(args)
        if list(args[:2]) == ["issue", "note"]:
            self.answers[f"api --paginate {API}/issues/5/notes"].append({"body": args[-1]})
        return out


def _both_labels(*notes) -> FakeGlab:
    """Issue 5 carrying both owner labels, with a concrete owner action in its body."""
    labels = ["needs-owner", "needs-validation"]
    row = {**_issue(labels), "description": "- [ ] sign up for the paid mail service"}
    rows = {f"issue list --repo example-org/demo --all --label {label}": [row] for label in labels}
    return StatefulGlab(_forge(labels, notes).answers | rows | {"issue view": row})


class StepTests(unittest.TestCase):
    """The writers post only a note the owner can act on."""

    def test_mark_finish_and_amend_refuse_a_note_with_no_exact_step(self) -> None:
        writers = (["mark", "demo#5", "--kind", "validate-after", "--reason", "r", "--try", "open it"],
                   ["finish", "demo#5", "--pr", "9", "--verified", "no", "--gap", "device:the mic level moves",
                    "--try", "open it"],
                   ["amend", "demo#5"])
        bad = (([], "--run"),
               (["--run", "terminal: tray.bat --restart"], "--expect"),
               (["--run", "terminal: run the documented command", "--expect", "the icon comes back"], "documented"),
               (["--run", "browser: https://example.com", "--expect", "it works"], "--expect"),
               (["--run", "terminal: Q:\\fleet\\tray.bat", "--expect", "the icon comes back"], "<root>"))
        for extra, named in bad:
            for argv in writers:
                fake = _forge(["bug"], **{f"api {API}/merge_requests/9": {},
                                          f"api --paginate {API}/merge_requests/9/diffs": []})
                code, out = _cli(argv + extra, fake)
                self.assertEqual((code, _posted(fake)), (2, []), (argv, extra, out))
                self.assertIn(named, out)

    def test_mark_posts_the_step_and_gate_prints_it(self) -> None:
        fake = _forge([])
        code, out = _cli(["mark", "demo#5", "--kind", "before-start", "--reason", "r",
                          "--try", "restart the tray and say done", *STEP], fake)
        self.assertEqual(code, 0, out)
        _, out = _cli(["gate", "demo#5"], _forge(["needs-owner"], _posted(fake)))
        self.assertIn("RUN=terminal: <root>\\demo\\tray.bat --restart", out)
        self.assertIn("EXPECT=the tray icon comes back", out)

    def test_amend_adds_the_step_and_keeps_the_rest_of_the_note(self) -> None:
        fake = _forge(["needs-owner"], [BLOCK])
        code, out = _cli(["amend", "demo#5", *STEP], fake)
        self.assertEqual(code, 0, out)
        note = block.parse_block(_posted(fake)[0])
        self.assertEqual((note["kind"], note["try"], note["since"], note["expect"]),
                         ("before-start", "create it", "2026-11-17", "the tray icon comes back"))
        self.assertFalse([call for call in fake.calls if call[:2] == ["issue", "update"]])


class ListRepairTests(unittest.TestCase):
    def test_a_missing_note_is_written_from_the_closing_merge_request(self) -> None:
        action = "sign up for the paid mail service first"
        fake = _forge(["needs-owner"], mrs=["https://gitlab.com/example-org/demo/-/merge_requests/9"],
                      **{f"api {API}/merge_requests/9": {"description": f"- [ ] {action}"}})
        code, items = _list(fake)
        item = items["before-start"]
        self.assertEqual((code, item["note"], item["try"]), (0, forge.NOTE_NO_RUN, action))
        self.assertEqual(len(_posted(fake)), 1)

    def test_what_cannot_be_written_is_its_own_state(self) -> None:
        for answers, state, code in (({}, forge.NOTE_UNREPAIRABLE, 0),
                                     ({"issue view": forge.GhError("401")}, forge.NOTE_UNKNOWN, 3)):
            fake = _forge(["needs-owner"], **answers)
            fake.answers.update(answers)
            got, items = _list(fake)
            self.assertEqual((got, items["before-start"]["note"], _posted(fake)), (code, state, []))

    def test_both_labels_with_no_note_get_one_note_each_and_only_once(self) -> None:
        fake = _both_labels()
        for argv in (["list"], ["list"], ["repair", "--apply"]):
            code, out = _cli([*argv, "--repo", "demo"], fake)
            self.assertEqual(code, 0, out)
        self.assertEqual(sorted(block.parse_block(text)["kind"] for text in _posted(fake)), sorted(block.LABELS))

    def test_both_labels_with_a_note_each_are_read_and_never_rewritten(self) -> None:
        notes = [block.format_block(kind, "why", f"the {kind} step", (), "2026-11-17")
                 for kind in (block.BEFORE_START, block.VALIDATE_AFTER)]
        fake = _both_labels(*notes)
        _, items = _list(fake)
        self.assertEqual({kind: item["try"] for kind, item in items.items()},
                         {kind: f"the {kind} step" for kind in block.LABELS})
        _, out = _cli(["repair", "--repo", "demo", "--apply"], fake)
        self.assertIn("before=0", out)
        # The gate reads its own note under the newer note of the other kind.
        _, out = _cli(["gate", "demo#5"], fake)
        self.assertIn("TRY=the before-start step", out)
        self.assertEqual(_posted(fake), [])

    def test_a_cleared_block_ends_the_notes_of_both_kinds(self) -> None:
        notes = [block.format_block(kind, "why", "try it", (), "2026-11-17")
                 for kind in (block.BEFORE_START, block.VALIDATE_AFTER)]
        cleared = block.format_block(block.CLEARED, "answered", "", (), "2026-11-18", answer="ok")
        _, out = _cli(["list", "--repo", "demo", "--no-repair"], _both_labels(*notes, cleared))
        self.assertEqual(out.count("note=missing"), 2, out)

    def test_a_long_thread_is_read_past_its_first_page(self) -> None:
        pages = json.dumps([{"body": "first"}]) + json.dumps([{"body": BLOCK}])
        with mock.patch.object(forge, "_glab", return_value=pages):
            self.assertEqual(forge._notes("demo", 5), ["first", BLOCK])


class ReclassifyTests(unittest.TestCase):
    def test_the_merge_request_in_a_proof_link_is_re_read(self) -> None:
        url = "https://gitlab.com/example-org/demo/-/merge_requests/9"
        note = block.format_block(block.VALIDATE_AFTER, "involves a third-party account", "try it",
                                  [url], "2026-11-17")
        diffs = f"api --paginate {API}/merge_requests/9/diffs"
        fake = _forge(["needs-validation"], [note], **{diffs: []})
        code, out = _cli(["reclassify", "--repo", "demo"], fake)
        self.assertEqual(code, 0, out)
        self.assertIn("RECLASS would-clear demo#5 dropped=no third-party account involved", out)
        self.assertTrue([call for call in fake.calls if " ".join(call).startswith(diffs)], fake.calls)
        self.assertEqual(_posted(fake), [])


class DrainIntakeTests(unittest.TestCase):
    def test_gitlab_rows_feed_the_verbatim_intake(self) -> None:
        body = "<!-- audit-managed: kind=slop -->\n- [ ] remove the dead helper"
        rows = [{"iid": 3, "title": "audit: slop findings", "description": body, "labels": []},
                {"iid": 4, "title": "x", "description": body, "labels": ["owner::needs-owner"]},
                {"iid": 6, "title": "plain", "description": "no marker", "labels": []}]
        with mock.patch.object(forge, "_glab", FakeGlab({"issue list": rows})):
            issues = drain._repo_issues("demo")
        adds, skips = drain.select_intake(issues, {"lanes": [], "queue": [], "waiting_on_owner": []}, set(), set())
        self.assertEqual([a["ref"] for a in adds], ["demo#3"])
        self.assertEqual(skips, [("demo#4", "label-needs-owner")])

    def test_a_repo_glab_cannot_read_is_an_error_row(self) -> None:
        with mock.patch.object(forge, "fleet_repo_names", return_value=["demo"]), \
                mock.patch.object(forge, "_glab", FakeGlab({"issue list": forge.GhError("glab not installed")})):
            self.assertEqual(drain.fetch_open_issues(), ([], [("demo", "glab not installed")]))


class GuardSlotsTests(unittest.TestCase):
    def test_an_off_switch_never_holds(self) -> None:
        with mock.patch.object(chief_guard, "chief_ops", return_value="SLOTS_IDLE=off reason=auto-drain-off\n"):
            self.assertIsNone(chief_guard.slots_hold(0.0))


if __name__ == "__main__":
    unittest.main()
