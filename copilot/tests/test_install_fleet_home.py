"""Tests for the installer's read of ~/.fleet (stdlib unittest).

Run:  python -m unittest discover -s tests -v

Each test points FLEET_HOME, COPILOT_HOME and USERPROFILE at a temp folder, so the machine's
real ~/.fleet and ~/.copilot are never read or written.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_lib"))
sys.path.insert(0, str(REPO))

import fleet_home  # noqa: E402
import install  # noqa: E402

CONFIG_ENV = ("FLEET_HOME", "FLEET_CONFIG_HOME", "FLEET_ROOT")


def venv_python(home: Path) -> Path:
    return home / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


class FleetHomeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        env = {k: v for k, v in os.environ.items() if k not in CONFIG_ENV}
        env["FLEET_HOME"] = str(self.tmp / "fleet")
        env["COPILOT_HOME"] = str(self.tmp / "copilot-home")
        env["USERPROFILE"] = str(self.tmp / "profile")
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config = self.tmp / "config-repo"
        self.root = self.tmp / "root"
        self.checkout = self.root / "app-launcher-lite"
        for folder in (self.config, self.root, self.checkout, self.tmp / "fleet"):
            folder.mkdir(parents=True)
        python = venv_python(self.config)
        python.parent.mkdir(parents=True)
        python.write_text("", encoding="utf-8")

    def write_fleet(self, body: str) -> None:
        (self.tmp / "fleet" / "fleet.toml").write_text(body, encoding="utf-8")

    def good_fleet(self, version: int = 1) -> None:
        # as_posix keeps a Windows path free of TOML escapes
        self.write_fleet(f'version = {version}\nconfig_kind = "fleet-config-lite"\n'
                         f'config_home = "{self.config.as_posix()}"\nfleet_root = "{self.root.as_posix()}"\n')

    def test_absent_derives_as_before_and_says_nothing(self) -> None:
        with mock.patch.object(install, "resolve_python", return_value="C:/own/python.exe"):
            self.assertEqual(install.pick_python(), ("C:/own/python.exe", "found on this machine"))
        self.assertEqual(fleet_home.notes(str(self.checkout)), [])

    def test_file_names_the_config_venv_python(self) -> None:
        self.good_fleet()
        python, source = install.pick_python()
        self.assertEqual(Path(python), venv_python(self.config))
        self.assertTrue(source.startswith("from file:"), source)
        self.assertEqual(fleet_home.notes(str(self.checkout)), [])

    def test_environment_outranks_the_file(self) -> None:
        self.good_fleet()
        other = self.tmp / "other-config"
        python = venv_python(other)
        python.parent.mkdir(parents=True)
        python.write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"FLEET_CONFIG_HOME": str(other)}):
            found, source = install.pick_python()
        self.assertEqual(Path(found), python)
        self.assertEqual(source, "from env:FLEET_CONFIG_HOME")

    def test_unusable_file_warns_once_and_falls_back(self) -> None:
        for body in ("version = [", 'version = 2\nconfig_home = "x"\n'):
            with self.subTest(body=body):
                self.write_fleet(body)
                notes = fleet_home.notes(str(self.checkout))
                self.assertEqual(len(notes), 1, notes)
                self.assertIn("derives its paths as before", notes[0])
                with mock.patch.object(install, "resolve_python", return_value="C:/own/python.exe"):
                    self.assertEqual(install.pick_python()[0], "C:/own/python.exe")

    def test_config_home_without_a_venv_warns_and_falls_back(self) -> None:
        self.good_fleet()
        venv_python(self.config).unlink()
        notes = fleet_home.notes(str(self.checkout))
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("does not exist", notes[0])
        with mock.patch.object(install, "resolve_python", return_value="C:/own/python.exe"):
            self.assertEqual(install.pick_python()[0], "C:/own/python.exe")

    def test_a_checkout_outside_the_fleet_root_warns_and_still_points_at_itself(self) -> None:
        self.good_fleet()
        elsewhere = self.tmp / "elsewhere" / "app-launcher-lite"
        elsewhere.mkdir(parents=True)
        notes = fleet_home.notes(str(elsewhere))
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("not directly under the fleet root", notes[0])
        self.assertIn(str(elsewhere), notes[0])

    def test_install_renders_the_hooks_with_the_config_python(self) -> None:
        self.good_fleet()
        webapp_config = self.tmp / "webapp_config.json"
        webapp_config.write_text(json.dumps({"skills_dir": ""}), encoding="utf-8")
        out = io.StringIO()
        with mock.patch.object(install, "WEBAPP_CONFIG", str(webapp_config)), contextlib.redirect_stdout(out):
            code = install.main(["--skip-checklist"])
        self.assertEqual(code, 0, out.getvalue())
        hook = self.tmp / "copilot-home" / "hooks" / "app-launcher-lite-session-state.json"
        text = hook.read_text(encoding="utf-8")
        self.assertIn(f"& '{venv_python(self.config).as_posix()}' '", text)
        self.assertIn("from file:", out.getvalue())
        self.assertNotIn("[warn] ~/.fleet", out.getvalue())

    def test_the_resolver_keeps_absent_apart_from_unusable(self) -> None:
        self.assertEqual(fleet_home.config_home().source, fleet_home.ABSENT)
        self.write_fleet('version = 1\nconfig_home = "relative/path"\n')
        answer = fleet_home.config_home()
        self.assertTrue(answer.unusable)
        self.assertIn("not an absolute path", answer.reason)


if __name__ == "__main__":
    unittest.main()
