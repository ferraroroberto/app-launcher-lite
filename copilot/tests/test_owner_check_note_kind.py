"""`finish`, `clear` and `amend` act on the note of the right kind (stdlib unittest).

Run:  python -m unittest discover -s tests -v

An issue with both owner labels holds two notes; the newest comment says nothing
about which one a command is for. `_glab` is replaced by a fake GitLab that keeps
its writes, so no network is touched.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_lib"))

import gitlab_namespace  # noqa: E402
from owner_check import block, cli  # noqa: E402
from owner_check import github as forge  # noqa: E402

MR = "https://gitlab.com/example-org/demo/-/merge_requests/9"
BOTH = ("needs-owner", "needs-validation")
STEP = ["--run", "terminal: <root>\\demo\\tray.bat --restart", "--expect", "the tray icon comes back"]


def setUpModule() -> None:
    """The namespace comes from the live launcher; pin it so no test reads the real one."""
    for patcher in (mock.patch.object(gitlab_namespace, "from_config", return_value=("example-org", "")),
                    mock.patch.object(gitlab_namespace, "resolve_host", return_value="gitlab.com")):
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


def _note(kind: str, try_text: str, proof: tuple = ()) -> str:
    return block.format_block(kind, "why", try_text, proof, "2026-11-01")


BEFORE = _note(block.BEFORE_START, "plug the spare drive in")
AFTER = _note(block.VALIDATE_AFTER, "open the export page", (MR,))


class Forge:
    """Issues by number as `(labels, notes)`; label edits and notes are there on the next read.

    Merge request 9 changes one ordinary source file, so `finish` rules `none`.
    """

    def __init__(self, issues: dict) -> None:
        self.issues = {n: (list(labels), list(notes)) for n, (labels, notes) in issues.items()}
        self.posted: list = []  # `(number, body)` per note written
        self.edits: list = []  # issue number per label edit

    def _row(self, number: int) -> dict:
        return {"iid": number, "title": "T", "description": "body", "state": "opened",
                "labels": list(self.issues[number][0])}

    def __call__(self, args) -> str:
        args = list(args)
        verb = args[:2]
        if verb == ["issue", "view"]:
            return json.dumps(self._row(int(args[2])))
        if verb == ["issue", "list"]:
            label = args[args.index("--label") + 1]
            return json.dumps([self._row(n) for n, (labels, _) in self.issues.items() if label in labels])
        if verb == ["issue", "update"]:
            self.edits.append(int(args[2]))
            labels = self.issues[int(args[2])][0]
            for flag, value in zip(args, args[1:]):
                if flag == "--unlabel":
                    labels.remove(value)
            return ""
        if verb == ["issue", "note"]:
            self.issues[int(args[2])][1].append(args[-1])
            self.posted.append((int(args[2]), args[-1]))
            return ""
        path = args[-1]
        if path.endswith("/closed_by"):
            return "[]"
        if "/notes?" in path:
            number = int(path.split("/issues/")[1].split("/")[0])
            return json.dumps([{"body": text} for text in self.issues[number][1]])
        if "/merge_requests/9/diffs" in path:
            return json.dumps([{"new_path": "src/app.py"}])
        if path.endswith("/merge_requests/9"):
            return "{}"
        raise forge.GhError(f"unscripted: {' '.join(args)}")

    def labels(self) -> dict:
        return {n: sorted(labels) for n, (labels, _) in self.issues.items()}

    def standing(self, number: int, kind: str) -> str:
        return str((block.open_block(self.issues[number][1], kind) or {}).get("try", ""))


def _cli(argv: list, fake: Forge) -> tuple:
    out = io.StringIO()
    with mock.patch.object(forge, "_glab", fake), contextlib.redirect_stdout(out):
        code = cli.main(argv)
    return code, out.getvalue()


class FinishTests(unittest.TestCase):
    def test_finish_retracts_its_own_mark_under_a_newer_before_start_note(self) -> None:
        fake = Forge({7: (BOTH, (AFTER, BEFORE))})
        code, out = _cli(["finish", "demo#7", "--pr", "9", "--verified", "yes"], fake)
        self.assertEqual((code, fake.labels()[7]), (0, ["needs-owner"]), out)
        self.assertIn("RETRACTED=yes label=needs-validation", out)
        # The retraction ends the validate-after note only.
        self.assertEqual((fake.standing(7, block.BEFORE_START), fake.standing(7, block.VALIDATE_AFTER)),
                         ("plug the spare drive in", ""))


class ClearTests(unittest.TestCase):
    def test_each_labels_siblings_are_matched_against_that_labels_note(self) -> None:
        other = _note(block.VALIDATE_AFTER, "check the totals column")
        fake = Forge({
            7: (BOTH, (BEFORE, AFTER)),
            8: (("needs-owner",), (BEFORE,)),
            9: (("needs-validation",), (AFTER,)),
            10: (BOTH, (other, BEFORE)),
            11: (("needs-owner",), (_note(block.BEFORE_START, "open the export page"),)),
            12: (BOTH, (BEFORE, AFTER)),
        })
        code, out = _cli(["clear", "demo#7", "--answer", "done"], fake)
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.labels(), {7: [], 8: [], 9: [], 10: ["needs-validation"], 11: ["needs-owner"], 12: []})
        # A sibling cleared for one kind keeps its other note.
        self.assertEqual(fake.standing(10, block.VALIDATE_AFTER), "check the totals column")
        # Each sibling is written once, even one matched for both kinds.
        self.assertEqual(sorted(n for n, _ in fake.posted), [7, 8, 9, 10, 12])
        self.assertEqual(sorted(fake.edits), [7, 8, 9, 10, 12])

    def test_a_newer_note_of_an_unlabelled_kind_is_not_the_answered_one(self) -> None:
        fake = Forge({7: (("needs-owner",), (BEFORE, AFTER)), 8: (("needs-owner",), (BEFORE,)),
                      9: (("needs-validation",), (AFTER,))})
        code, out = _cli(["clear", "demo#7", "--answer", "done"], fake)
        self.assertEqual(code, 0, out)
        self.assertEqual((fake.labels()[8], fake.labels()[9]), ([], ["needs-validation"]), out)


class AmendTests(unittest.TestCase):
    def test_two_labels_without_kind_are_refused(self) -> None:
        fake = Forge({7: (BOTH, (BEFORE, AFTER))})
        code, out = _cli(["amend", "demo#7", *STEP], fake)
        self.assertEqual((code, fake.posted), (2, []), out)
        self.assertIn("--kind", out)

    def test_kind_picks_the_note(self) -> None:
        for kind, try_text in ((block.BEFORE_START, "plug the spare drive in"),
                               (block.VALIDATE_AFTER, "open the export page")):
            fake = Forge({7: (BOTH, (BEFORE, AFTER))})
            code, out = _cli(["amend", "demo#7", "--kind", kind, *STEP], fake)
            self.assertEqual(code, 0, out)
            posted = block.parse_block(fake.posted[0][1])
            self.assertEqual((posted["kind"], posted["try"]), (kind, try_text))

    def test_one_label_needs_no_kind_and_takes_that_labels_note(self) -> None:
        fake = Forge({7: (("needs-owner",), (BEFORE, AFTER))})
        code, out = _cli(["amend", "demo#7", *STEP], fake)
        self.assertEqual(code, 0, out)
        self.assertEqual(block.parse_block(fake.posted[0][1])["kind"], block.BEFORE_START)

    def test_a_kind_the_issue_is_not_labelled_for_is_refused(self) -> None:
        fake = Forge({7: (("needs-owner",), (BEFORE, AFTER))})
        code, out = _cli(["amend", "demo#7", "--kind", block.VALIDATE_AFTER, *STEP], fake)
        self.assertEqual((code, fake.posted), (2, []), out)
        self.assertIn("AMENDED=refused", out)


if __name__ == "__main__":
    unittest.main()
