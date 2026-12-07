"""Team OS skill sources: grouped listing, per-source launch with arguments, Settings writes."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.team_os import last_session, ledger
from src.webapp_config import update_webapp_config


def _checkout(root: Path, *skills: str) -> Path:
    for skill in skills:
        folder = root / ".github" / "skills" / skill
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: The {skill} skill.\n---\n# {skill}\n", encoding="utf-8"
        )
        (folder / "memory").mkdir()
        (folder / "memory" / "notes.md").write_text(f"private {skill} note", encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def _bypass_gate(monkeypatch):
    """Launches and content reads are passkey routes; the TestClient host counts as the PC."""
    from src import middleware

    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS", frozenset({"testclient", "127.0.0.1", "::1", "localhost"})
    )


@pytest.fixture
def two_sources(team_os_client, tmp_path):
    """team_os_client with a second source: its own skills folder and a separate working folder."""
    client, app, overrides = team_os_client
    toolkit = _checkout(tmp_path / "toolkit", "model-check", "journal-daily")
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    # Saved, not just set in memory: a pin or a Settings write re-reads the file.
    app.state.webapp_config = update_webapp_config(
        team_os_dir=str(overrides["team_os_dir"]),
        skill_sources=[
            {"id": "team-os", "label": "Team OS", "skills_dir": str(overrides["team_os_dir"]),
             "cwd": str(overrides["team_os_dir"])},
            {"id": "toolkit", "label": "Toolkit", "skills_dir": str(toolkit), "cwd": str(knowledge)},
        ],
    )
    return client, app, {"toolkit": toolkit, "knowledge": knowledge, **overrides}


@pytest.fixture
def captured(monkeypatch):
    from app.webapp.routers import team_os as team_os_router

    seen: dict = {}

    def fake_spawn(project_dir, name, flags, port, kind, agent, rows=40, cols=120, history_lines=None):
        seen.update(project_dir=str(project_dir), name=name, flags=flags, kind=kind)
        return {"session_id": "s1", "kind": kind}

    monkeypatch.setattr(team_os_router, "spawn_claude_session", fake_spawn)
    return seen


class TestListing:
    def test_team_os_dir_alone_is_one_group_with_the_same_skills(self, team_os_client):
        client, _, _ = team_os_client
        body = client.get("/api/team-os/skills").json()
        assert [g["source"] for g in body["groups"]] == ["team-os"]
        assert body["groups"][0]["label"] == "Team OS"
        assert body["groups"][0]["skills"] == body["skills"]
        assert [s["id"] for s in body["skills"]] == ["journal-daily"]
        assert body["available"] is True

    def test_two_sources_list_one_group_each(self, two_sources):
        client, _, _ = two_sources
        body = client.get("/api/team-os/skills").json()
        assert [g["source"] for g in body["groups"]] == ["team-os", "toolkit"]
        assert [s["id"] for s in body["groups"][1]["skills"]] == ["journal-daily", "model-check"]
        # The top-level list stays the first source's, for a client that predates sources.
        assert [s["id"] for s in body["skills"]] == ["journal-daily"]

    def test_a_skill_of_the_same_name_in_two_sources_is_pinned_separately(self, two_sources):
        client, _, _ = two_sources
        first, second = (g["skills"][0] for g in client.get("/api/team-os/skills").json()["groups"])
        assert first["id"] == second["id"] == "journal-daily"
        assert (first["key"], second["key"]) == ("journal-daily", "toolkit/journal-daily")
        assert client.post("/api/team-os/favorites", json={"id": second["key"], "favorite": True}).status_code == 200
        groups = client.get("/api/team-os/skills").json()["groups"]
        assert [g["skills"][0]["is_favorite"] for g in groups] == [False, True]

    def test_a_source_with_no_skills_folder_is_unavailable_and_the_other_still_lists(self, two_sources, tmp_path):
        client, app, _ = two_sources
        app.state.webapp_config.skill_sources[1]["skills_dir"] = str(tmp_path / "gone")
        body = client.get("/api/team-os/skills").json()
        assert [g["available"] for g in body["groups"]] == [True, False]
        assert body["available"] is True


class TestLaunchFromASource:
    def test_second_source_starts_in_its_cwd_and_runs_the_skill_with_args(self, two_sources, captured):
        client, _, paths = two_sources
        resp = client.post(
            "/api/team-os/sources/toolkit/skills/model-check/launch",
            json={"mode": "pty", "args": "orders --depth 2"},
        )
        assert resp.status_code == 200, resp.text
        assert Path(captured["project_dir"]) == paths["knowledge"]
        assert captured["flags"].endswith(' -i "/model-check orders --depth 2"')
        assert captured["name"] == "model-check"
        assert resp.json()["source"] == "toolkit"

    def test_no_args_is_the_bare_skill(self, two_sources, captured):
        client, _, _ = two_sources
        client.post("/api/team-os/sources/toolkit/skills/model-check/launch", json={"mode": "pty", "args": "  "})
        assert captured["flags"].endswith(' -i "/model-check"')

    def test_the_stamp_for_a_second_source_does_not_move_the_first_sources_skill(self, two_sources, captured):
        client, _, _ = two_sources
        client.post("/api/team-os/sources/toolkit/skills/journal-daily/launch", json={})
        assert set(ledger.read_last_launched()) == {"toolkit/journal-daily"}

    def test_the_old_route_launches_the_first_source(self, two_sources, captured):
        client, _, paths = two_sources
        resp = client.post("/api/team-os/skills/journal-daily/launch", json={"args": "today"})
        assert resp.status_code == 200, resp.text
        assert Path(captured["project_dir"]) == paths["team_os_dir"]
        assert captured["flags"].endswith(' -i "/journal-daily today"')
        assert set(ledger.read_last_launched()) == {"journal-daily"}

    def test_resume_drops_the_prompt_and_the_args(self, two_sources, captured):
        client, _, _ = two_sources
        client.post(
            "/api/team-os/sources/toolkit/skills/model-check/launch", json={"resume": True, "args": "orders"}
        )
        assert "model-check" not in captured["flags"] and "orders" not in captured["flags"]
        assert "--resume" in captured["flags"]

    def test_unknown_source_is_404(self, two_sources, captured):
        client, _, _ = two_sources
        resp = client.post("/api/team-os/sources/nope/skills/model-check/launch", json={})
        assert resp.status_code == 404
        assert "unknown skill source" in resp.json()["detail"]
        assert captured == {}

    def test_a_skill_of_another_source_is_404(self, two_sources, captured):
        client, _, _ = two_sources
        assert client.post("/api/team-os/sources/team-os/skills/model-check/launch", json={}).status_code == 404

    def test_a_missing_working_folder_is_a_400_naming_the_source(self, two_sources, captured):
        client, app, paths = two_sources
        app.state.webapp_config.skill_sources[1]["cwd"] = str(paths["knowledge"] / "gone")
        resp = client.post("/api/team-os/sources/toolkit/skills/model-check/launch", json={})
        assert resp.status_code == 400
        assert "Toolkit" in resp.json()["detail"]


class TestArgsAreRefused:
    URL = "/api/team-os/sources/toolkit/skills/model-check/launch"

    def test_a_newline_is_refused_with_its_own_message(self, two_sources, captured):
        client, _, _ = two_sources
        resp = client.post(self.URL, json={"args": "one\ntwo"})
        assert resp.status_code == 400
        assert "one line" in resp.json()["detail"]
        assert captured == {}

    def test_over_the_cap_is_refused_with_its_own_message(self, two_sources, captured):
        client, _, _ = two_sources
        resp = client.post(self.URL, json={"args": "a" * 301})
        assert resp.status_code == 400
        assert "at most 300" in resp.json()["detail"]
        assert captured == {}

    def test_the_cap_itself_is_allowed(self, two_sources, captured):
        client, _, _ = two_sources
        assert client.post(self.URL, json={"args": "a" * 300}).status_code == 200

    @pytest.mark.parametrize("char", list("&|;<>^%$`'\""))
    def test_a_shell_metacharacter_is_refused_naming_it(self, two_sources, captured, char):
        client, _, _ = two_sources
        resp = client.post(self.URL, json={"args": f"orders {char} calc"})
        assert resp.status_code == 400
        assert repr(char) in resp.json()["detail"]
        assert captured == {}

    def test_a_non_text_value_is_refused(self, two_sources, captured):
        client, _, _ = two_sources
        assert client.post(self.URL, json={"args": ["a"]}).status_code == 400


class TestContentBrowserOfASource:
    def test_files_and_file_follow_the_source_param(self, two_sources):
        client, _, _ = two_sources
        files = client.get("/api/team-os/skills/model-check/files?source=toolkit")
        assert files.status_code == 200, files.text
        paths = [f["path"] for f in files.json()["files"]]
        note = next(p for p in paths if p.endswith("notes.md"))
        assert client.get("/api/team-os/file", params={"path": note, "source": "toolkit"}).json()[
            "content"
        ] == "private model-check note"
        # The same path is not a file of the first source.
        assert client.get("/api/team-os/file", params={"path": note}).status_code == 404

    def test_unknown_source_is_404(self, two_sources):
        client, _, _ = two_sources
        assert client.get("/api/team-os/skills/model-check/files?source=nope").status_code == 404


class TestSettingsWrites:
    def _write(self, client, rows):
        return client.post("/api/config", json={"skill_sources": rows})

    def test_an_install_with_only_team_os_dir_reports_the_migrated_source_and_saves_nothing(self, team_os_client):
        client, app, paths = team_os_client
        body = client.get("/api/config").json()
        assert body["skill_sources"] == [{
            "id": "team-os", "label": "Team OS",
            "skills_dir": str(paths["team_os_dir"]), "cwd": str(paths["team_os_dir"]),
        }]
        assert body["skill_sources_saved"] is False
        assert app.state.webapp_config.skill_sources == []

    def test_saving_a_list_makes_it_the_tabs_sources(self, two_sources, tmp_path):
        client, app, paths = two_sources
        rows = [{"label": "Toolkit", "skills_dir": str(paths["toolkit"]), "cwd": str(paths["knowledge"])}]
        resp = self._write(client, rows)
        assert resp.status_code == 200, resp.text
        saved = app.state.webapp_config.skill_sources
        assert saved == [{
            "id": "toolkit", "label": "Toolkit",
            "skills_dir": str(paths["toolkit"]), "cwd": str(paths["knowledge"]),
        }]
        assert [g["source"] for g in client.get("/api/team-os/skills").json()["groups"]] == ["toolkit"]
        assert client.get("/api/config").json()["skill_sources_saved"] is True

    def test_clearing_the_list_returns_to_team_os_dir(self, two_sources):
        client, _, _ = two_sources
        assert self._write(client, []).status_code == 200
        assert [g["source"] for g in client.get("/api/team-os/skills").json()["groups"]] == ["team-os"]

    @pytest.mark.parametrize(("change", "field"), [
        ({"label": ""}, "label"),
        ({"skills_dir": ""}, "skills_dir"),
        ({"cwd": "nowhere-at-all"}, "cwd"),
        ({"skills_dir": "nowhere-at-all"}, "skills_dir"),
        ({"id": "Bad Id"}, "id"),
    ])
    def test_a_bad_row_is_a_400_naming_its_field(self, two_sources, change, field):
        client, _, paths = two_sources
        row = {"id": "toolkit", "label": "Toolkit", "skills_dir": str(paths["toolkit"]), "cwd": str(paths["knowledge"])}
        resp = self._write(client, [row | change])
        assert resp.status_code == 400
        assert resp.json()["field"] == field and resp.json()["index"] == 0

    def test_a_repeated_id_or_label_is_refused(self, two_sources):
        client, _, paths = two_sources
        row = {"id": "toolkit", "label": "Toolkit", "skills_dir": str(paths["toolkit"]), "cwd": str(paths["knowledge"])}
        resp = self._write(client, [row, row | {"label": "Other"}])
        assert resp.status_code == 400 and resp.json()["field"] == "id"
        resp = self._write(client, [row, row | {"id": "second"}])
        assert resp.status_code == 400 and resp.json()["field"] == "label"

    def test_the_saved_list_survives_a_reload_and_never_rewrites_team_os_dir(self, two_sources):
        client, app, paths = two_sources
        before = app.state.webapp_config.team_os_dir
        row = {"label": "Toolkit", "skills_dir": str(paths["toolkit"]), "cwd": str(paths["knowledge"])}
        assert self._write(client, [row]).status_code == 200
        from src.webapp_config import load_webapp_config

        assert load_webapp_config(apply_env_override=False).skill_sources[0]["id"] == "toolkit"
        assert update_webapp_config().team_os_dir == before


class TestResumeLast:
    """Resume last: the conversation a launch created, reopened by the id the server recorded."""

    URL = "/api/team-os/skills/journal-daily/launch"

    @pytest.fixture(autouse=True)
    def _copilot_home(self, monkeypatch, tmp_path):
        monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))

    @staticmethod
    def _keep_log(tmp_path, session_id):
        log = tmp_path / "copilot-home" / "session-state" / session_id / "events.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text("{}\n", encoding="utf-8")

    @staticmethod
    def _state(client):
        return client.get("/api/team-os/skills").json()["skills"][0]["last_session"]

    def test_a_launch_picks_the_session_id_and_records_it(self, team_os_client, captured):
        client, _, _ = team_os_client
        assert client.post(self.URL, json={"args": "today"}).status_code == 200
        recorded = last_session.read_all()["journal-daily"]["session_id"]
        assert f"--session-id {recorded} -i " in captured["flags"]
        assert captured["flags"].endswith(' -i "/journal-daily today"')

    def test_resume_last_reopens_that_conversation_with_no_prompt(self, team_os_client, captured, tmp_path):
        client, _, _ = team_os_client
        client.post(self.URL, json={})
        recorded = last_session.read_all()["journal-daily"]["session_id"]
        self._keep_log(tmp_path, recorded)
        stamped = ledger.read_last_launched()

        resp = client.post(self.URL, json={"resume_last": True, "args": "ignored", "session_id": "someone-elses"})

        assert resp.status_code == 200, resp.text
        assert resp.json()["resume_last"] is True
        assert captured["flags"].startswith(f"--resume {recorded}")
        assert "-i" not in captured["flags"].split() and "--session-id" not in captured["flags"]
        assert "someone-elses" not in captured["flags"] and "ignored" not in captured["flags"]
        # Reopening an old conversation is not a new launch: neither record moves.
        assert ledger.read_last_launched() == stamped
        assert last_session.read_all()["journal-daily"]["session_id"] == recorded

    def test_the_picker_resume_records_nothing(self, team_os_client, captured):
        client, _, _ = team_os_client
        client.post(self.URL, json={"resume": True})
        assert last_session.read_all() == {}

    def test_a_conversation_that_is_gone_is_refused_and_nothing_is_spawned(self, team_os_client, captured):
        client, _, _ = team_os_client
        client.post(self.URL, json={})
        captured.clear()
        resp = client.post(self.URL, json={"resume_last": True})
        assert resp.status_code == 409
        assert "no longer on this PC" in resp.json()["detail"]
        assert captured == {}

    def test_a_skill_never_launched_here_is_refused(self, team_os_client, captured):
        client, _, _ = team_os_client
        resp = client.post(self.URL, json={"resume_last": True})
        assert resp.status_code == 409
        assert "was started from this app yet" in resp.json()["detail"]
        assert captured == {}

    def test_the_list_says_none_resumable_or_gone_and_never_the_id(self, team_os_client, captured, tmp_path):
        client, _, _ = team_os_client
        assert self._state(client) == "none"
        client.post(self.URL, json={})
        assert self._state(client) == "gone"
        recorded = last_session.read_all()["journal-daily"]["session_id"]
        self._keep_log(tmp_path, recorded)
        assert self._state(client) == "resumable"
        assert recorded not in client.get("/api/team-os/skills").text

    def test_a_second_source_keeps_its_own_conversation(self, two_sources, captured):
        client, _, _ = two_sources
        client.post("/api/team-os/sources/toolkit/skills/journal-daily/launch", json={})
        assert set(last_session.read_all()) == {"toolkit/journal-daily"}
