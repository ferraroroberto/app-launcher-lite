"""`dispatch` refuses a folder Copilot has not trusted (stdlib unittest).

A fake Copilot home in a temp dir stands in for `config.json`; the launcher is the loopback stub
from test_chief_lanes, so a refusal is proved by no POST reaching it.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from test_chief_lanes import DispatchCase, _ops

from chief import launcher, lite_trust

# Captured at import, before any test patches the rail out.
_REAL_TRUST_REFUSAL = lite_trust.trust_refusal


class TrustRailTests(DispatchCase):
    """`dispatch` refuses a folder Copilot has not trusted, with a fake Copilot home and no spawn."""

    def setUp(self) -> None:
        super().setUp()
        self.trust.side_effect = _REAL_TRUST_REFUSAL
        self.copilot_home = self.state / "copilot-home"
        self.copilot_home.mkdir()
        self.repos = self.state / "repos"
        (self.repos / "demo").mkdir(parents=True)
        for patcher in (mock.patch.object(launcher, "REPOS_ROOT", self.repos),
                        mock.patch.dict(os.environ, {"COPILOT_HOME": str(self.copilot_home)})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.stub.routes["/api/board/issues/start"] = (200, {"session": {"session_id": "lane-1"}})

    def _config(self, text: str) -> None:
        (self.copilot_home / "config.json").write_text(text, encoding="utf-8")

    def _dispatch(self) -> tuple:
        return _ops("dispatch", "demo", "7", "--base-url", self.stub.url)

    def test_untrusted_folder_is_refused_and_nothing_spawns(self) -> None:
        self._config(json.dumps({"trustedFolders": [str(self.repos / "other")], "token": "SECRET-VALUE"}))
        code, out = self._dispatch()
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED=folder not trusted", out)
        self.assertNotIn("SECRET-VALUE", out)
        self.assertEqual(self.stub.posts, [])

    def test_absent_key_trusts_nothing(self) -> None:
        self._config("{}")
        code, out = self._dispatch()
        self.assertEqual((code, self.stub.posts), (1, []), out)
        self.assertIn("REFUSED=folder not trusted", out)

    def test_unreadable_config_is_unknown_never_trusted(self) -> None:
        for text in (None, "not json", '{"trustedFolders": "a-string"}'):
            with self.subTest(config=text):
                path = self.copilot_home / "config.json"
                path.unlink(missing_ok=True)
                if text is not None:
                    self._config(text)
                code, out = self._dispatch()
                self.assertEqual((code, self.stub.posts), (1, []), out)
                self.assertIn("REFUSED=folder trust unknown", out)

    def test_a_trusted_folder_dispatches_as_before(self) -> None:
        # Copilot's own file: whole-line // comments above the JSON, backslash paths, any drive-letter case.
        folder = str(self.repos / "demo").replace("/", "\\").swapcase() if os.name == "nt" else str(self.repos / "demo")
        self._config("// managed by Copilot\n// do not edit\n" + json.dumps({"trustedFolders": [folder]}))
        code, out = self._dispatch()
        self.assertEqual(code, 0, out)
        self.assertIn("DISPATCHED session=lane-1 repo=demo issue=7", out)
        self.assertEqual(len(self.stub.posts), 1)

    def test_refusal_names_the_config_file_it_read(self) -> None:
        self._config(json.dumps({"trustedFolders": []}))
        _, out = self._dispatch()
        self.assertIn(str(self.copilot_home / "config.json"), out)

    def _assert_trusted(self, entry: str) -> None:
        self._config(json.dumps({"trustedFolders": [entry]}))
        code, out = self._dispatch()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.stub.posts), 1)

    def test_a_trusted_parent_folder_covers_the_repo(self) -> None:
        # Copilot 1.0.129 skips its prompt in a subfolder of a trusted entry.
        self._assert_trusted(str(self.repos))

    def test_trailing_separator_and_forward_slashes_match(self) -> None:
        for entry in (str(self.repos / "demo") + os.sep, (self.repos / "demo").as_posix()):
            with self.subTest(entry=entry):
                self.stub.posts.clear()
                self._assert_trusted(entry)

    def test_a_name_prefix_is_not_a_parent(self) -> None:
        self._config(json.dumps({"trustedFolders": [str(self.repos / "dem")]}))
        code, out = self._dispatch()
        self.assertEqual((code, self.stub.posts), (1, []), out)
        self.assertIn("REFUSED=folder not trusted", out)

    def test_a_linked_projects_folder_matches_either_spelling(self) -> None:
        # The launcher starts Copilot in `<projects_dir>/<repo>` as spelled, the chief reads the folder resolved.
        link = self.state / "linked-repos"
        try:
            os.symlink(self.repos, link, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            import subprocess
            subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(self.repos)], check=True,
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self._assert_trusted(str(link / "demo"))
        self.stub.posts.clear()
        with mock.patch.object(launcher, "REPOS_ROOT", link):
            self._assert_trusted(str(self.repos / "demo"))

    def test_a_launcher_that_does_not_answer_is_unknown_never_not_trusted(self) -> None:
        url = self.stub.url
        self.stub.close()  # the port now refuses, as WinError 10061 does
        self.trust.side_effect = AssertionError("trust must not be judged without the launcher")
        code, out = _ops("dispatch", "demo", "7", "--base-url", url)
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED=issue skills unknown: the launcher did not answer (", out)
        self.assertNotIn("not trusted", out)


if __name__ == "__main__":
    unittest.main()
