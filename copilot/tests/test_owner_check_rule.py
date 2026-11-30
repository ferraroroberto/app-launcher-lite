"""Tests for the owner-check rule's hardware and session gap types (stdlib unittest).

Run:  python -m unittest discover -s tests -v

The cases are fleet-config's, so a re-port of `owner_check/rule.py` that
classifies one of them differently fails here.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_lib"))

from owner_check import rule  # noqa: E402

NEW_CLASSES = ("input-device", "desktop-session", "second-machine")


class GapTypeTests(unittest.TestCase):
    def test_an_owner_only_gap_keeps_its_own_kind(self) -> None:
        for text in (
            "input-device:the pen draws a pressure-sensitive stroke and the eraser end clears it",
            "input-device:a stylus drag on the digitizer moves the card",
            "desktop-session:Ctrl+Alt+F9 starts the recording while the desktop is locked",
            "desktop-session:the third-party recording app captures the window on the interactive desktop",
            "second-machine:the installer runs on a clean second computer",
            "second-machine:another machine pulls the repo and starts the tray",
        ):
            with self.subTest(text=text):
                self.assertEqual(rule.parse_gap(text)[0], text.partition(":")[0])

    def test_the_older_labels_stay_accepted_for_the_same_criteria(self) -> None:
        for text in ("physical:the pen draws a stroke and a drag moves it on the digitizer",
                     "physical:the installer runs on a clean second computer"):
            with self.subTest(text=text):
                self.assertEqual(rule.parse_gap(text)[0], "physical")

    def test_a_kind_names_its_item_and_an_automatable_gap_is_refused(self) -> None:
        for text, named in (
            ("input-device:the card moves", "names no physical input device"),
            ("input-device:the pen button opens the menu in the screenshot", "design-review"),
            ("desktop-session:the overlay opens", "names no locked or interactive desktop"),
            ("desktop-session:the tray restart works while the desktop is locked", "restart recipe"),
            ("second-machine:the overlay opens", "names no second machine"),
            ("second-machine:a second machine pulls over ssh", "SSH"),
            ("second-machine:a clean second computer runs after waiting for #123", "blocked-by"),
        ):
            with self.subTest(text=text), self.assertRaises(ValueError) as caught:
                rule.parse_gap(text)
            self.assertIn(named, str(caught.exception))

    def test_a_recorded_gap_reads_back(self) -> None:
        for cls in NEW_CLASSES:
            with self.subTest(cls=cls):
                self.assertEqual(rule.recorded_gap(rule.gap_reason(cls, "x")), (cls, "x"))


if __name__ == "__main__":
    unittest.main()
