"""The Team OS tab's pins, last-launched stamps and skills reached through links into a pack."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.team_os import ledger
from tests._links import make_dir_link


@pytest.fixture(autouse=True)
def _bypass_gate(monkeypatch):
    """Launches and file reads are private-network routes; the TestClient host counts as the PC."""
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


def _fake_spawn(monkeypatch) -> None:
    from app.webapp.routers import team_os as team_os_router

    def spawn(project_dir, name, flags, port, kind, agent, rows=40, cols=120, history_lines=None):
        return {"session_id": "s1", "kind": kind}

    monkeypatch.setattr(team_os_router, "spawn_claude_session", spawn)


def _skill(client, skill_id: str = "journal-daily") -> dict:
    return next(s for s in client.get("/api/team-os/skills").json()["skills"] if s["id"] == skill_id)


class TestPins:
    @pytest.fixture(autouse=True)
    def _saved_team_os_dir(self, team_os_client):
        """A pin saves the config and reloads it, so the checkout must be in the saved file too."""
        from src.webapp_config import update_webapp_config

        _, app, overrides = team_os_client
        app.state.webapp_config = update_webapp_config(team_os_dir=str(overrides["team_os_dir"]))

    def test_pin_then_unpin_round_trips_and_persists(self, team_os_client):
        from src.webapp_config import load_webapp_config

        client, app, _ = team_os_client
        assert _skill(client)["is_favorite"] is False

        resp = client.post("/api/team-os/favorites", json={"id": "journal-daily", "favorite": True})
        assert resp.status_code == 200
        assert resp.json()["team_os_favorites"] == ["journal-daily"]
        assert app.state.webapp_config.team_os_favorites == ["journal-daily"]
        assert load_webapp_config().team_os_favorites == ["journal-daily"]
        assert _skill(client)["is_favorite"] is True

        client.post("/api/team-os/favorites", json={"id": "journal-daily", "favorite": False})
        assert _skill(client)["is_favorite"] is False

    def test_pinning_twice_or_unpinning_an_absent_id_is_a_no_op(self, team_os_client):
        client, app, _ = team_os_client
        for _ in range(2):
            client.post("/api/team-os/favorites", json={"id": "journal-daily", "favorite": True})
        assert app.state.webapp_config.team_os_favorites == ["journal-daily"]
        resp = client.post("/api/team-os/favorites", json={"id": "nope", "favorite": False})
        assert resp.status_code == 200
        assert app.state.webapp_config.team_os_favorites == ["journal-daily"]

    def test_a_missing_id_is_a_400(self, team_os_client):
        client, _, _ = team_os_client
        assert client.post("/api/team-os/favorites", json={"favorite": True}).status_code == 400


class TestLastLaunched:
    def test_a_never_launched_skill_has_no_stamp(self, team_os_client):
        client, _, _ = team_os_client
        assert _skill(client)["last_launched"] is None

    def test_a_launch_stamps_the_skill(self, team_os_client, monkeypatch):
        client, _, _ = team_os_client
        _fake_spawn(monkeypatch)
        assert client.post("/api/team-os/skills/journal-daily/launch", json={"mode": "pty"}).status_code == 200
        assert _skill(client)["last_launched"] == pytest.approx(ledger.read_last_launched()["journal-daily"])
        assert _skill(client)["last_launched"] > 0

    def test_opening_the_resume_picker_is_not_a_launch(self, team_os_client, monkeypatch):
        client, _, _ = team_os_client
        _fake_spawn(monkeypatch)
        client.post("/api/team-os/skills/journal-daily/launch", json={"mode": "pty", "resume": True})
        assert _skill(client)["last_launched"] is None

    def test_a_ledger_that_cannot_be_written_does_not_fail_the_launch(self, team_os_client, monkeypatch):
        client, _, _ = team_os_client
        _fake_spawn(monkeypatch)

        def refuse(_skill_id):
            raise OSError("disk full")

        monkeypatch.setattr(ledger, "record_launch", refuse)
        resp = client.post("/api/team-os/skills/journal-daily/launch", json={"mode": "pty"})
        assert resp.status_code == 200, resp.text


class TestSkillsThroughLinks:
    """The engine's ``identity`` is a link into a pack beside it; a skill folder that is a link is not listed."""

    @pytest.fixture
    def linked(self, webapp_client, tmp_path: Path):
        client, app, _ = webapp_client
        pack = tmp_path / "pack"
        skill = pack / "skills" / "standup"
        (skill / "conversations").mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: standup\ndescription: Daily.\n---\n", encoding="utf-8")
        (skill / "conversations" / "2026-01-01-0900-mon.md").write_text("log", encoding="utf-8")
        (pack / "identity").mkdir()
        (pack / "identity" / "who.md").write_text("me", encoding="utf-8")
        (tmp_path / "outside.md").write_text("secret", encoding="utf-8")
        engine = tmp_path / "engine"
        engine.mkdir()
        make_dir_link(engine / "identity", pack / "identity")
        # A skill folder that is a link is never listed (the shared scan skips it); the pack is its own source.
        make_dir_link(engine / ".github" / "skills" / "linked-standup", skill)
        real = engine / ".github" / "skills" / "standup"
        (real / "conversations").mkdir(parents=True)
        (real / "SKILL.md").write_text("---\nname: standup\ndescription: Daily.\n---\n", encoding="utf-8")
        (real / "conversations" / "2026-01-01-0900-mon.md").write_text("log", encoding="utf-8")
        app.state.webapp_config.team_os_dir = str(engine)
        return client

    def test_a_skill_folder_that_is_a_link_is_not_listed(self, linked):
        body = linked.get("/api/team-os/skills").json()
        assert [s["id"] for s in body["skills"]] == ["standup"]
        assert body["skills"][0]["skill_md"].replace("\\", "/") == ".github/skills/standup/SKILL.md"

    def test_a_skills_files_and_the_linked_identity_are_listed_and_readable(self, linked):
        files = linked.get("/api/team-os/skills/standup/files").json()["files"]
        paths = {f["path"].replace("\\", "/") for f in files}
        assert ".github/skills/standup/SKILL.md" in paths
        assert ".github/skills/standup/conversations/2026-01-01-0900-mon.md" in paths
        assert "identity/who.md" in paths
        body = linked.get("/api/team-os/file?path=.github/skills/standup/SKILL.md").json()
        assert "name: standup" in body["content"]
        assert linked.get("/api/team-os/file?path=identity/who.md").json()["content"] == "me"

    def test_a_path_out_of_the_link_is_still_refused(self, linked):
        for rel in (".github/skills/standup/../../../../outside.md", "identity/../../outside.md"):
            assert linked.get("/api/team-os/file", params={"path": rel}).status_code == 400

    def test_a_conversation_log_can_be_deleted_but_the_skill_file_cannot(self, linked, tmp_path):
        log = ".github/skills/standup/conversations/2026-01-01-0900-mon.md"
        assert linked.delete("/api/team-os/file", params={"path": ".github/skills/standup/SKILL.md"}).status_code == 403
        assert linked.delete("/api/team-os/file", params={"path": log}).status_code == 200
        assert not (tmp_path / "engine" / ".github" / "skills" / "standup" / "conversations" / "2026-01-01-0900-mon.md").exists()
