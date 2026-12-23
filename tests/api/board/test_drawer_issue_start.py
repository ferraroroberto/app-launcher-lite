"""POST /api/board/issues/start: the server-built /issue-<mode> <N> prompt, the dispatch brief and chief-managed marking."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src._fleet_contract import fleet_python

# ------------------------------------------------------------- issue start


class TestIssueStart:

    @pytest.fixture
    def _spawn(self, webapp_client, monkeypatch):
        from app.webapp.routers.board import board as board_router
        captured: dict = {}

        def fake_spawn(project_dir, name, flags, port, kind, agent, rows, cols,
                       history_lines=None):
            captured.update(
                project_dir=project_dir, name=name, flags=flags,
                port=port, kind=kind, agent=agent, rows=rows, cols=cols,
                history_lines=history_lines,
            )
            return {"session_id": "spawned-1", "kind": "pty", "name": name}

        monkeypatch.setattr(board_router, "spawn_claude_session", fake_spawn)
        return captured

    def test_builds_server_side_prompt(self, webapp_client, _bypass_gate, _spawn):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "MyRepo", "number": 42, "mode": "start"},
        )
        assert resp.status_code == 200
        assert _spawn["flags"].endswith(' -i "/issue-start 42"')
        assert Path(_spawn["project_dir"]).name == "myrepo"
        assert _spawn["kind"] == "pty" and _spawn["agent"] == "copilot"
        assert resp.json()["session"]["session_id"] == "spawned-1"

    def test_a_missing_issue_skill_refuses_the_start_naming_it(
        self, webapp_client, _bypass_gate, _spawn, tmp_path
    ):
        """A lane that has no /issue-start to run is refused, and nothing spawns."""
        client, app, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        own = tmp_path / "own-skills"
        for name in ("issue-add", "issue-yolo", "issue-finish"):
            (own / name).mkdir(parents=True)
            (own / name / "SKILL.md").touch()
        app.state.webapp_config.skills_dir = str(own)
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start"},
        )
        assert resp.status_code == 409
        assert "missing skill issue-start" in resp.json()["detail"]
        assert _spawn == {}
        (own / "issue-start").mkdir()
        (own / "issue-start" / "SKILL.md").touch()
        assert client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start"},
        ).status_code == 200

    def test_yolo_mode(self, webapp_client, _bypass_gate, _spawn):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 7, "mode": "yolo"},
        )
        assert _spawn["flags"].endswith(' "/issue-yolo 7"')

    def test_rejects_bad_mode_and_number(self, webapp_client, _bypass_gate, _spawn):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        base = {"repo": "myrepo", "number": 1, "mode": "start"}
        assert client.post(
            "/api/board/issues/start", json={**base, "mode": "add; rm -rf"}
        ).status_code == 400
        assert client.post(
            "/api/board/issues/start", json={**base, "number": "abc"}
        ).status_code == 400
        assert client.post(
            "/api/board/issues/start", json={**base, "number": -3}
        ).status_code == 400

    @pytest.mark.parametrize("model", ["gpt-6-luna", "copilot:gpt-5.6-sol"])
    def test_model_overrides_persisted_coding_model(
        self, webapp_client, _bypass_gate, _spawn, model
    ):
        """The dispatch bar's selector governs one-tap starts too."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 9, "mode": "start",
                  "model": model},
        )
        assert f"--model {model.split(':')[-1]}" in _spawn["flags"]
        assert _spawn["flags"].endswith(' -i "/issue-start 9"')
        assert _spawn["agent"] == "copilot"

    def test_absent_model_keeps_persisted_coding_model(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """No ``model`` keeps the saved Copilot model, unchanged."""
        client, app, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 9, "mode": "start"},
        )
        assert f"--model {app.state.webapp_config.copilot_model}" in _spawn["flags"]
        assert _spawn["agent"] == "copilot"

    def test_unknown_model_400s(self, webapp_client, _bypass_gate, _spawn):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 7, "mode": "start",
                  "model": "haiku"},
        )
        assert resp.status_code == 400
        assert "unknown model" in resp.json()["detail"]
        assert "Settings" in resp.json()["detail"]
        assert not _spawn

    def test_unknown_repo_is_404(self, webapp_client, _bypass_gate, _spawn):
        client, _, _ = webapp_client
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "not-checked-out", "number": 1, "mode": "start"},
        )
        assert resp.status_code == 404

    def test_title_auto_names_the_spawned_session(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """#467: a Board start carrying the issue title renames the spawned
        session after it, via the #458 manual-override path (a launcher-side
        ``manual_title`` set — no PTY typing, so no readiness wait)."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={
                "repo": "myrepo", "number": 42, "mode": "start",
                "title": "Board tab: auto-name a started session",
            },
        )
        assert resp.status_code == 200
        assert '--name "Board tab: auto-name a started session"' in _spawn["flags"]
        overrides["session"].rename.assert_called_once_with(
            8466, "spawned-1", "Board tab: auto-name a started session"
        )

    def test_unsafe_title_remains_launcher_only(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """A shell-sensitive issue title never reaches a native CLI flag."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        title = "docs & release"
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start", "title": title},
        )
        assert resp.status_code == 200
        assert "--name" not in _spawn["flags"]
        overrides["session"].rename.assert_called_once_with(8466, "spawned-1", title)

    def test_blank_title_skips_rename(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """No title (or whitespace-only) → no rename call; the session keeps
        its automatic title precedence."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start", "title": "   "},
        )
        assert resp.status_code == 200
        overrides["session"].rename.assert_not_called()

    def test_rename_failure_does_not_fail_the_launch(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """A rename error is best-effort — the launch still succeeds (#467)."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        overrides["session"].rename.side_effect = (
            overrides["session"].SessionHostError("boom", 502)
        )
        resp = client.post(
            "/api/board/issues/start",
            json={
                "repo": "myrepo", "number": 42, "mode": "yolo",
                "title": "some issue title",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["session"]["session_id"] == "spawned-1"


class TestIssueStartEffort:
    """A dispatch's per-launch ``effort`` overrides the Coding tab's per-model
    effort, 400s when the model does not offer it, and is echoed only off the
    built command line."""

    _spawn = TestIssueStart._spawn

    def _start(self, client, overrides, **extra):
        (overrides["tmp_projects_dir"] / "myrepo").mkdir(exist_ok=True)
        return client.post("/api/board/issues/start", json={
            "repo": "myrepo", "number": 9, "mode": "start", **extra})

    def test_effort_overrides_the_saved_effort_and_is_echoed(
        self, webapp_client, _bypass_gate, _spawn
    ):
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, model="copilot:gpt-6-luna", effort="low")
        assert resp.status_code == 200
        assert "--model gpt-6-luna" in _spawn["flags"] and "--effort low" in _spawn["flags"]
        assert resp.json()["effort"] == "low"

    def test_absent_effort_builds_the_same_command_and_echoes_nothing(
        self, webapp_client, _bypass_gate, _spawn
    ):
        from src.launching.flags import build_copilot_flags
        client, app, overrides = webapp_client
        resp = self._start(client, overrides)
        assert _spawn["flags"] == build_copilot_flags(app.state.webapp_config) + ' -i "/issue-start 9"'
        assert "effort" not in resp.json()

    def test_effort_applies_to_the_persisted_model_when_none_is_sent(
        self, webapp_client, _bypass_gate, _spawn
    ):
        client, app, overrides = webapp_client
        assert self._start(client, overrides, effort="Medium").json()["effort"] == "medium"
        assert f"--model {app.state.webapp_config.copilot_model}" in _spawn["flags"]
        assert "--effort medium" in _spawn["flags"]

    def test_effort_without_an_explicit_model_is_not_echoed(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """Copilot's own pick rejects an effort, so none is sent or claimed."""
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, model="default", effort="low")
        assert resp.status_code == 200
        assert "--effort" not in _spawn["flags"] and "--model" not in _spawn["flags"]
        assert "effort" not in resp.json()

    @pytest.mark.parametrize("effort", ["ultra", "off", 3])
    def test_an_effort_copilot_does_not_offer_is_a_400_naming_the_allowed(
        self, webapp_client, _bypass_gate, _spawn, effort
    ):
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, model="copilot:gpt-6-luna", effort=effort)
        assert resp.status_code == 400
        if isinstance(effort, str):
            assert resp.json()["detail"].endswith(
                "allowed: none, minimal, low, medium, high, xhigh, max")
        assert not _spawn

class TestIssueStartContext:
    """A dispatch's per-launch ``context`` overrides the saved context tier in
    both directions, 400s on any other value, and is echoed only off the built
    command line."""

    _spawn = TestIssueStart._spawn

    def _start(self, client, overrides, **extra):
        (overrides["tmp_projects_dir"] / "myrepo").mkdir(exist_ok=True)
        return client.post("/api/board/issues/start", json={
            "repo": "myrepo", "number": 9, "mode": "start", **extra})

    @pytest.mark.parametrize("saved,sent", [
        ("default", "long_context"), ("long_context", "default")])
    def test_context_overrides_the_saved_tier_and_is_echoed(
        self, webapp_client, _bypass_gate, _spawn, saved, sent
    ):
        client, app, overrides = webapp_client
        app.state.webapp_config.copilot_context = saved
        resp = self._start(client, overrides, context=sent)
        assert resp.status_code == 200
        assert f"--context {sent}" in _spawn["flags"]
        assert f"--context {saved}" not in _spawn["flags"]
        assert resp.json()["context"] == sent
        assert app.state.webapp_config.copilot_context == saved

    def test_context_is_normalised_like_effort(
        self, webapp_client, _bypass_gate, _spawn
    ):
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, context=" Long_Context ")
        assert resp.json()["context"] == "long_context"

    def test_absent_context_builds_the_same_command_and_echoes_nothing(
        self, webapp_client, _bypass_gate, _spawn
    ):
        from src.launching.flags import build_copilot_flags
        client, app, overrides = webapp_client
        resp = self._start(client, overrides)
        assert _spawn["flags"] == build_copilot_flags(app.state.webapp_config) + ' -i "/issue-start 9"'
        assert "context" not in resp.json()

    @pytest.mark.parametrize("context", ["huge", "", "LONG", 3])
    def test_an_unknown_context_is_a_400_and_spawns_nothing(
        self, webapp_client, _bypass_gate, _spawn, context
    ):
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, context=context)
        assert resp.status_code == 400
        if isinstance(context, str):
            assert resp.json()["detail"].endswith("allowed: default, long_context")
        assert not _spawn


class TestIssueStartBrief:
    """#1114: an optional dispatch brief rides the launch command as a
    launcher-generated ``--brief <path>`` — never as client text."""

    _spawn = TestIssueStart._spawn

    @pytest.fixture(autouse=True)
    def _briefs_dir(self, tmp_path, monkeypatch):
        from src.chief.lanes import dispatch_brief
        d = tmp_path / "briefs"
        monkeypatch.setattr(dispatch_brief, "BRIEFS_DIR", d)
        return d

    def _start(self, client, overrides, **extra):
        (overrides["tmp_projects_dir"] / "myrepo").mkdir(exist_ok=True)
        return client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "yolo", **extra},
        )

    def test_hostile_brief_never_reaches_the_command_line(
        self, webapp_client, _bypass_gate, _spawn, _briefs_dir
    ):
        client, _, overrides = webapp_client
        brief = 'ship it"; rm -rf / & echo "pwned\nsecond line ^| %PATH% `x`'
        resp = self._start(client, overrides, brief=brief)
        assert resp.status_code == 200
        flags = _spawn["flags"]
        tail = re.search(r' "/issue-yolo 42 --brief ([^"]+)"$', flags)
        assert tail, flags
        path = Path(tail.group(1))
        assert re.fullmatch(r"[0-9a-f]{32}\.md", path.name)
        assert path.parent == _briefs_dir
        assert re.fullmatch(r"[A-Za-z0-9:/._-]+", tail.group(1))
        for fragment in ('rm -rf', 'pwned', '\n', '^|', '%PATH%', 'ship it'):
            assert fragment not in flags
        assert path.read_text(encoding="utf-8") == brief
        assert resp.json()["launched"] == f"/issue-yolo 42 --brief {tail.group(1)}"

    def test_null_brief_is_absent(self, webapp_client, _bypass_gate, _spawn, _briefs_dir):
        client, _, overrides = webapp_client
        assert self._start(client, overrides, brief=None).status_code == 200
        assert _spawn["flags"].endswith(' "/issue-yolo 42"')
        assert not _briefs_dir.exists()

    @pytest.mark.parametrize(
        "brief,detail",
        [
            ("", "brief is empty"),
            ("  \n\t ", "brief is empty"),
            (123, "brief must be a string"),
            ("x" * 20_001, "brief too large: 20001 chars (max 20000)"),
        ],
        ids=["empty", "whitespace", "not-a-string", "oversize"],
    )
    def test_bad_brief_400s_before_spawning(
        self, webapp_client, _bypass_gate, _spawn, _briefs_dir, brief, detail
    ):
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, brief=brief)
        assert resp.status_code == 400
        assert resp.json()["detail"] == detail
        assert not _spawn
        assert not _briefs_dir.exists()

    def test_failed_spawn_discards_its_brief(
        self, webapp_client, _bypass_gate, monkeypatch, _briefs_dir
    ):
        from app.webapp.routers.board import board as board_router

        def boom(*a, **k):
            raise OSError("no such executable")

        monkeypatch.setattr(board_router, "spawn_claude_session", boom)
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, brief="scope: just #42")
        assert resp.status_code == 400
        assert list(_briefs_dir.glob("*.md")) == []

    def test_audit_records_size_never_content(
        self, webapp_client, _bypass_gate, _spawn
    ):
        from app.webapp.routers.board import board as board_router
        client, _, overrides = webapp_client
        brief = "SECRET-SCOPE-MARKER only #42"
        assert self._start(client, overrides, brief=brief).status_code == 200
        call = board_router.audit.audit_event.call_args
        assert call.kwargs["brief_chars"] == len(brief)
        assert "SECRET-SCOPE-MARKER" not in repr(board_router.audit.mock_calls)


# ---------------------------------------------- chief-managed marking (#474)
#
# `start_issue` is the path chief actually calls over loopback -- never
# through `chief_ops.py dispatch`'s own CLI-side marking, so without this
# the worker it spawns never got a `chief-managed.json` entry. Gated on a
# live chief PTY session being present so a human driving the Board on this
# same machine never gets their own dispatch marked.


class TestChiefManagedMarking:

    @pytest.fixture
    def _spawn(self, webapp_client, monkeypatch):
        from app.webapp.routers.board import board as board_router
        captured: dict = {}

        def fake_spawn(project_dir, name, flags, port, kind, agent, rows, cols,
                       history_lines=None):
            captured.update(name=name)
            return {"session_id": "spawned-1", "kind": "pty", "name": name}

        monkeypatch.setattr(board_router, "spawn_claude_session", fake_spawn)
        return captured

    @pytest.fixture
    def _fleet_config_repo(self, webapp_client):
        """The chief's folder (``fleet_config_dir``) holding a fake
        `chief_managed.py`, so the `.exists()` check in `_mark_chief_managed`
        succeeds without ever really invoking a subprocess (`subprocess.run`
        is faked below)."""
        _, app, overrides = webapp_client
        repo = overrides["tmp_projects_dir"] / "copilot"
        (repo / "skills" / "_lib").mkdir(parents=True)
        (repo / "skills" / "_lib" / "chief_managed.py").touch()
        for name in ("issue-add", "issue-start", "issue-yolo", "issue-finish"):
            (repo / "skills" / name).mkdir()
            (repo / "skills" / name / "SKILL.md").touch()
        app.state.webapp_config.fleet_config_dir = str(repo)
        return repo

    @pytest.fixture
    def _fake_run(self, monkeypatch):
        from app.webapp.routers.board import board_chief
        calls: list = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return MagicMock(returncode=0)

        monkeypatch.setattr(board_chief.subprocess, "run", fake_run)
        return calls

    def _set_live_sessions(self, overrides, sessions):
        overrides["session"].list_sessions.return_value = sessions

    @pytest.fixture
    def _mirror_asked(self, monkeypatch):
        """Each launch that got as far as the PC-window decision (#1283).
        The probe answers no, so no window is ever spawned by a test."""
        from app.webapp.routers import _helpers
        asked: list = []
        monkeypatch.setattr(
            _helpers, "should_mirror_to_pc",
            lambda show, request, body: asked.append(dict(body)) or False,
        )
        return asked

    def test_marks_when_chief_alive_and_loopback(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo, _fake_run,
        _mirror_asked,
    ):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        self._set_live_sessions(overrides, [
            {"session_id": "chief-1", "kind": "pty", "alive": True, "label": "chief"},
        ])
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start"},
        )
        assert resp.status_code == 200
        assert len(_fake_run) == 1
        cmd = _fake_run[0]
        assert cmd[2:] == ["mark", "spawned-1", "myrepo", "42"]
        # The interpreter `fleet_python` picks: `python.exe` on Windows, the
        # running interpreter on a runner with no `Scripts/` venv.
        assert cmd[0] == str(fleet_python(_fleet_config_repo))
        assert cmd[1].endswith("chief_managed.py")
        # #1283: `chief_ops.py dispatch` lands here, and opens no PC window.
        assert _mirror_asked == []
        # The owner's own ▶ from a browser still gets the usual rule.
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 43, "mode": "start", "in_page": True},
        )
        assert resp.status_code == 200
        assert [b.get("in_page") for b in _mirror_asked] == [True]

    def test_does_not_mark_without_a_live_chief_session(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo, _fake_run,
        _mirror_asked,
    ):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        self._set_live_sessions(overrides, [])  # no chief session alive
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start"},
        )
        assert resp.status_code == 200
        assert _fake_run == []
        # No chief behind it: the usual PC-window rule still decides.
        assert len(_mirror_asked) == 1

    def test_marking_failure_does_not_fail_the_launch(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo, monkeypatch,
    ):
        """Mirrors `test_rename_failure_does_not_fail_the_launch` -- a
        subprocess error while marking is best-effort, never fatal to the
        dispatch (matches `chief_ops.py cmd_dispatch`'s own try/except)."""
        from app.webapp.routers.board import board_chief

        def raising_run(cmd, **kwargs):
            raise OSError("boom")

        monkeypatch.setattr(board_chief.subprocess, "run", raising_run)
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        self._set_live_sessions(overrides, [
            {"session_id": "chief-1", "kind": "pty", "alive": True, "label": "chief"},
        ])
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start"},
        )
        assert resp.status_code == 200
        assert resp.json()["session"]["session_id"] == "spawned-1"

    # #1579: a chief-dispatched lane is named after its issue, not after the
    # launch command the first-prompt capture would otherwise read.

    def _dispatch(self, webapp_client, monkeypatch, *, chief: bool, cached,
                  body_extra=None):
        from src.clients import gitlab as github_client

        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir(exist_ok=True)
        monkeypatch.setattr(
            github_client, "snapshot", lambda: {"issues": cached}
        )
        self._set_live_sessions(overrides, [
            {"session_id": "chief-1", "kind": "pty", "alive": True,
             "label": "chief"},
        ] if chief else [])
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start",
                  **(body_extra or {})},
        )
        assert resp.status_code == 200
        return overrides["session"].rename

    _CACHED = [
        {"repo": "other", "number": 42, "title": "Wrong repo"},
        {"repo": "MyRepo", "number": 42, "title": "Stop: vendored recipe"},
    ]

    def test_chief_dispatch_is_named_repo_number_and_cached_title(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo,
        _fake_run, _mirror_asked, monkeypatch,
    ):
        rename = self._dispatch(
            webapp_client, monkeypatch, chief=True, cached=self._CACHED)
        rename.assert_called_once_with(
            8466, "spawned-1", "myrepo#42 Stop: vendored recipe")

    def test_chief_dispatch_without_a_cached_title_falls_back_to_repo_number(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo,
        _fake_run, _mirror_asked, monkeypatch,
    ):
        rename = self._dispatch(
            webapp_client, monkeypatch, chief=True, cached=[])
        rename.assert_called_once_with(8466, "spawned-1", "myrepo#42")

    def test_manual_start_keeps_todays_naming(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo,
        _fake_run, _mirror_asked, monkeypatch,
    ):
        # No chief alive: no title -> no rename at all; a title -> the title.
        rename = self._dispatch(
            webapp_client, monkeypatch, chief=False, cached=self._CACHED)
        rename.assert_not_called()
        rename = self._dispatch(
            webapp_client, monkeypatch, chief=False, cached=self._CACHED,
            body_extra={"title": "Card title"})
        rename.assert_called_once_with(8466, "spawned-1", "Card title")

