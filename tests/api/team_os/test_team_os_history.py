"""Team OS conversation history: the list, its search and a resume on the capture's own session id."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import board
from src.clients import session as session_client
from src.team_os import history, live_state, titles
from src.team_os.live_state import state_of
from src.webapp_config import load_webapp_config, update_webapp_config
from tests._pc_trust import treat_testclient_as_pc

SID = "11111111-2222-4333-8444-555555555555"
OTHER_SID = "66666666-7777-4888-8999-000000000000"
LIST_URL = "/api/team-os/sources/team-os/skills/journal-daily/conversations"
RESUME_URL = LIST_URL + "/resume"


@pytest.fixture
def live_sessions(monkeypatch):
    """What the session host lists: nothing, until a test adds a session or breaks the host."""
    host = {"sessions": [], "down": False}

    def _list(_port):
        if host["down"]:
            raise session_client.SessionHostError("down")
        return host["sessions"]

    monkeypatch.setattr(session_client, "list_sessions", _list)
    return host


@pytest.fixture(autouse=True)
def _private_routes_reachable(monkeypatch, tmp_path, live_sessions):
    """Passkey routes: the TestClient host counts as the PC. Copilot's home is a scratch folder."""

    treat_testclient_as_pc(monkeypatch)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))


def _conversations(team_os_client) -> Path:
    _, _, overrides = team_os_client
    folder = Path(overrides["team_os_dir"]) / ".claude" / "skills" / "journal-daily" / "conversations"
    assert folder.is_dir()
    return folder


def _capture(folder: Path, name: str, sid: str, body: str, agent: str = "copilot") -> Path:
    path = folder / name
    path.write_text(f'<!-- capture sid="{sid}" agent="{agent}" -->\n\n**You**: {body}\n', encoding="utf-8")
    return path


def _session_folder(tmp_path: Path, sid: str) -> None:
    folder = tmp_path / "copilot-home" / "session-state" / sid
    folder.mkdir(parents=True)
    (folder / "workspace.yaml").write_text(f"id: {sid}\n", encoding="utf-8")


class TestList:
    def test_a_capture_with_its_session_folder_is_resumable(self, team_os_client, tmp_path):
        client = team_os_client[0]
        _capture(_conversations(team_os_client), "2026-12-01-0900-plan-the-week.md", SID, "plan the week")
        _session_folder(tmp_path, SID)
        body = client.get(LIST_URL).json()
        row = next(r for r in body["conversations"] if r["file"] == "2026-12-01-0900-plan-the-week.md")
        assert body["available"] is True
        assert (row["title"], row["date"], row["resumable"], row["reason"]) == ("plan the week", "2026-12-01", True, "")
        assert row["path"].endswith("2026-12-01-0900-plan-the-week.md")

    def test_a_capture_whose_session_is_gone_reads_but_says_why_it_cannot_resume(self, team_os_client):
        client = team_os_client[0]
        _capture(_conversations(team_os_client), "2026-12-01-0900-gone.md", SID, "x")
        row = next(r for r in client.get(LIST_URL).json()["conversations"] if r["file"].endswith("gone.md"))
        assert (row["readable"], row["resumable"]) == (True, False)
        assert "no session folder" in row["reason"]

    def test_a_claude_capture_is_readable_only(self, team_os_client):
        client = team_os_client[0]
        _capture(_conversations(team_os_client), "2026-12-01-0900-other.md", SID, "x", agent="claude")
        row = next(r for r in client.get(LIST_URL).json()["conversations"] if r["file"].endswith("other.md"))
        assert (row["readable"], row["resumable"]) == (True, False)
        assert "another harness" in row["reason"]

    def test_the_pipelines_digest_titles_a_row_and_a_missing_one_falls_back_to_the_name(self, team_os_client):
        client = team_os_client[0]
        folder = _conversations(team_os_client)
        _capture(folder, "2026-12-02-1000-a.md", SID, "x")
        _capture(folder, "2026-12-02-1100-budget-review.md", OTHER_SID, "y")
        (folder / "index.json").write_text(
            json.dumps([{"file": "2026-12-02-1000-a.md", "title": "Owner title", "topic": "Budget", "summary": "Costs"}]),
            encoding="utf-8",
        )
        body = client.get(LIST_URL).json()
        rows = {r["file"]: r for r in body["conversations"]}
        assert body["indexed"] is True
        assert (rows["2026-12-02-1000-a.md"]["title"], rows["2026-12-02-1000-a.md"]["topic"]) == ("Owner title", "Budget")
        assert rows["2026-12-02-1100-budget-review.md"]["title"] == "budget review"

    def test_newest_first_with_the_archive_included_and_index_md_left_out(self, team_os_client):
        client = team_os_client[0]
        folder = _conversations(team_os_client)
        (folder / "archive").mkdir()
        _capture(folder, "2026-12-03-0900-new.md", SID, "x")
        _capture(folder / "archive", "2026-11-01-0900-old.md", OTHER_SID, "y")
        (folder / "index.md").write_text("# index", encoding="utf-8")
        rows = client.get(LIST_URL).json()["conversations"]
        names = [r["file"] for r in rows]
        assert names == sorted(names, reverse=True) and "index.md" not in names
        assert next(r for r in rows if r["file"].endswith("old.md"))["archived"] is True

    def test_a_skill_with_no_conversations_folder_is_unavailable_not_empty(self, team_os_client):
        client = team_os_client[0]
        folder = _conversations(team_os_client)
        for item in folder.iterdir():
            item.unlink()
        folder.rmdir()
        assert client.get(LIST_URL).json()["available"] is False

    def test_an_empty_folder_is_available_with_no_rows(self, team_os_client):
        client = team_os_client[0]
        for item in _conversations(team_os_client).iterdir():
            if item.name != ".gitkeep":
                item.unlink()
        body = client.get(LIST_URL).json()
        assert (body["available"], body["conversations"], body["total"]) == (True, [], 0)

    def test_an_unknown_source_or_skill_is_404(self, team_os_client):
        client = team_os_client[0]
        assert client.get("/api/team-os/sources/nope/skills/journal-daily/conversations").status_code == 404
        assert client.get("/api/team-os/sources/team-os/skills/nope/conversations").status_code == 404


class TestSearch:
    @pytest.fixture(autouse=True)
    def _two_captures(self, team_os_client):
        folder = _conversations(team_os_client)
        _capture(folder, "2026-12-01-0900-alpha.md", SID, "the quarterly forecast is late")
        _capture(folder, "2026-12-02-0900-beta.md", OTHER_SID, "lunch plans")

    def test_matches_the_body_ignoring_case(self, team_os_client):
        rows = team_os_client[0].get(LIST_URL, params={"q": "FORECAST"}).json()["conversations"]
        assert [r["file"] for r in rows] == ["2026-12-01-0900-alpha.md"]

    def test_matches_the_file_name_and_no_match_is_empty_but_available(self, team_os_client):
        client = team_os_client[0]
        assert [r["file"] for r in client.get(LIST_URL, params={"q": "beta"}).json()["conversations"]] == [
            "2026-12-02-0900-beta.md"
        ]
        body = client.get(LIST_URL, params={"q": "zzz-nothing"}).json()
        assert (body["available"], body["conversations"]) == (True, [])


class TestResume:
    def test_runs_resume_on_the_captures_own_session_id_in_the_source_folder(self, team_os_client, tmp_path, captured):
        client, _, overrides = team_os_client
        _capture(_conversations(team_os_client), "2026-12-01-0900-plan.md", SID, "plan")
        _session_folder(tmp_path, SID)
        resp = client.post(RESUME_URL, json={"file": "2026-12-01-0900-plan.md", "mode": "pty"})
        assert resp.status_code == 200, resp.text
        assert f"--resume {SID}" in captured["flags"] and "-i " not in captured["flags"]
        assert Path(captured["project_dir"]) == Path(overrides["team_os_dir"])
        assert captured["kind"] == "pty" and resp.json()["conversation"] == "2026-12-01-0900-plan.md"

    def test_detached_mode_spawns_a_remote_session(self, team_os_client, tmp_path, captured):
        client = team_os_client[0]
        _capture(_conversations(team_os_client), "2026-12-01-0900-plan.md", SID, "plan")
        _session_folder(tmp_path, SID)
        client.post(RESUME_URL, json={"file": "2026-12-01-0900-plan.md", "mode": "remote"})
        assert captured["kind"] == "remote"

    def test_a_session_id_in_the_request_is_ignored(self, team_os_client, tmp_path, captured):
        client = team_os_client[0]
        _capture(_conversations(team_os_client), "2026-12-01-0900-plan.md", SID, "plan")
        _session_folder(tmp_path, SID)
        client.post(RESUME_URL, json={"file": "2026-12-01-0900-plan.md", "sid": str(uuid.uuid4())})
        assert f"--resume {SID}" in captured["flags"]

    @pytest.mark.parametrize("file_name", ["../x.md", "sub/x.md", "..\\x.md", "x.txt", "index.md", "", "C:/x.md"])
    def test_a_name_that_is_not_a_bare_capture_is_refused_before_a_spawn(self, team_os_client, captured, file_name):
        resp = team_os_client[0].post(RESUME_URL, json={"file": file_name})
        assert resp.status_code == 409 and captured == {}

    def test_a_missing_capture_a_gone_session_and_another_harness_are_each_a_409_with_a_reason(
        self, team_os_client, captured
    ):
        client = team_os_client[0]
        folder = _conversations(team_os_client)
        _capture(folder, "2026-12-01-0900-gone.md", SID, "x")
        _capture(folder, "2026-12-01-0900-claude.md", OTHER_SID, "x", agent="claude")
        details = [
            client.post(RESUME_URL, json={"file": name}).json()["detail"]
            for name in ("2026-12-09-0000-absent.md", "2026-12-01-0900-gone.md", "2026-12-01-0900-claude.md")
        ]
        assert details[0] == "That conversation capture is missing."
        assert "no session folder" in details[1] and "another harness" in details[2]
        assert captured == {}

    def test_a_model_off_the_list_is_a_400(self, team_os_client, tmp_path, captured):
        client = team_os_client[0]
        _capture(_conversations(team_os_client), "2026-12-01-0900-plan.md", SID, "plan")
        _session_folder(tmp_path, SID)
        resp = client.post(RESUME_URL, json={"file": "2026-12-01-0900-plan.md", "model": "not-a-model"})
        assert resp.status_code == 400 and captured == {}


def test_both_routes_are_passkey_gated():
    from src.middleware.routes import terminal_guard_level

    assert terminal_guard_level(LIST_URL) == "passkey"
    assert terminal_guard_level(RESUME_URL) == "passkey"


PLAN = "2026-12-01-0900-plan.md"
PIN_URL = LIST_URL + "/pin"


def _session(sid: str) -> dict:
    return {"session_id": "live-1", "alive": True, "kind": "pty", "name": "journal-daily",
            "flags": f"--resume {sid} --model model-alpha"}


def _row(client, file_name: str = PLAN) -> dict:
    return next(r for r in client.get(LIST_URL).json()["conversations"] if r["file"] == file_name)


class TestLiveMark:
    @pytest.mark.parametrize("statuses, mark", [
        ([], "none"), (["working"], "running"), (["tool-pending"], "running"),
        (["idle-finished"], "waiting"), (["awaiting-decision"], "waiting"),
        (["unknown"], "unknown"), ([None], "unknown"), (["idle", "working"], "running"),
    ])
    def test_the_mark_of_a_conversations_sessions(self, statuses, mark):
        assert state_of(statuses).value == mark

    def test_unknown_is_never_sent_as_none_and_the_session_id_never_leaves(
        self, team_os_client, live_sessions
    ):
        client = team_os_client[0]
        _capture(_conversations(team_os_client), PLAN, SID, "plan")
        row = _row(client)
        assert row["live"] == "none" and "sid" not in row
        live_sessions["sessions"] = [_session(SID)]
        # No hook state for the session: what it is doing cannot be told.
        assert _row(client)["live"] == "unknown"
        live_sessions["down"] = True
        assert _row(client)["live"] == "unknown"

    def test_stop_is_offered_only_the_sessions_on_the_conversation_now(self, monkeypatch):
        # "moved" was launched on this conversation and is on another one since.
        sessions = [{**_session(SID), "session_id": name} for name in ("moved", "stayed")]
        monkeypatch.setattr(live_state.board, "read_sessions_state", lambda _: {"rows": {}, "available": True})
        monkeypatch.setattr(live_state.board, "merge_sessions", lambda *_: [
            {"session_id": "moved", "state_sid": OTHER_SID, "status": "working"},
            {"session_id": "stayed", "state_sid": SID, "status": "working"},
        ])
        rows = [{"sid": SID}]
        live_state.mark_live(SimpleNamespace(sessions_state_file="state.json"), rows, sessions)
        assert rows == [{"live": "running", "live_now": False, "live_sessions": ["stayed"]}]

    def test_resume_opens_the_session_that_holds_it_and_refuses_when_it_cannot_tell(
        self, team_os_client, tmp_path, captured, live_sessions
    ):
        client = team_os_client[0]
        _capture(_conversations(team_os_client), PLAN, SID, "plan")
        _session_folder(tmp_path, SID)
        live_sessions["sessions"] = [_session(SID)]
        body = client.post(RESUME_URL, json={"file": PLAN}).json()
        assert body["already_open"] is True and body["session"]["session_id"] == "live-1"
        live_sessions["down"] = True
        assert client.post(RESUME_URL, json={"file": PLAN}).status_code == 409
        assert captured == {}


class TestPins:
    @pytest.fixture(autouse=True)
    def _folder_on_disk(self, team_os_client):
        """A save reloads the config file, so this test's Team OS folder has to be in it."""
        update_webapp_config(team_os_dir=str(team_os_client[2]["team_os_dir"]))

    def test_a_pin_persists_and_follows_a_rename_until_unpinned(self, team_os_client):
        client = team_os_client[0]
        folder = _conversations(team_os_client)
        _capture(folder, PLAN, SID, "plan")
        assert _row(client)["pinned"] is False
        assert client.post(PIN_URL, json={"file": PLAN, "pinned": True}).status_code == 200
        assert _row(client)["pinned"] is True
        assert load_webapp_config().team_os_conversation_pins == [f"journal-daily/{PLAN}"]
        path = _row(client)["path"]
        renamed = client.post("/api/team-os/file/rename", json={"path": path, "slug": "week"}).json()["name"]
        assert _row(client, renamed)["pinned"] is True
        client.post(PIN_URL, json={"file": renamed, "pinned": False})
        assert _row(client, renamed)["pinned"] is False

    def test_a_pinned_capture_older_than_the_cap_stays_listed(self, team_os_client, monkeypatch):
        client = team_os_client[0]
        folder = _conversations(team_os_client)
        for name in (PLAN, "2026-12-02-0900-newer.md"):
            _capture(folder, name, SID, "x")
        monkeypatch.setattr(history, "MAX_CONVERSATIONS", 1)
        client.post(PIN_URL, json={"file": PLAN, "pinned": True})
        assert _row(client)["pinned"] is True

    @pytest.mark.parametrize("body", [
        {"file": "../x.md", "pinned": True}, {"file": "x.txt", "pinned": True}, {"file": PLAN},
    ])
    def test_a_bad_pin_is_a_400(self, team_os_client, body):
        assert team_os_client[0].post(PIN_URL, json=body).status_code == 400


class TestNamesAndLiveNow:
    """A session's name and its conversation's title are one, and Live now reads the host."""

    CAPTURE = "2026-12-01-0900-plan-the-week.md"

    @pytest.fixture(autouse=True)
    def _host(self, team_os_client, tmp_path, monkeypatch, live_sessions):
        self.client, app, overrides = team_os_client
        self.cfg = app.state.webapp_config
        self.folder = str(overrides["team_os_dir"])
        self.host = live_sessions
        self.renamed = []

        def _rename(_port, sid, title):
            self.renamed.append((sid, title))
            session = next((s for s in self.host["sessions"] if s["session_id"] == sid), {})
            session["manual_title"] = title
            return dict(session)

        # The sessions router holds its own stubbed client; the Team OS routes use the module.
        monkeypatch.setattr(session_client, "rename", _rename)
        overrides["session"].rename.side_effect = _rename
        overrides["session"].list_sessions.side_effect = lambda _port: self.host["sessions"]
        _capture(_conversations(team_os_client), self.CAPTURE, SID, "plan the week")
        _session_folder(tmp_path, SID)

    def _session(self, session_id, flags="", folder=None, **extra):
        self.host["sessions"].append({
            "session_id": session_id, "alive": True, "flags": flags, "agent": "copilot",
            "project_dir": folder or self.folder, "name": "journal-daily", **extra,
        })

    def _rename_session(self, sid, title):
        return self.client.post(f"/api/claude-code/sessions/{sid}/rename", json={"title": title})

    def _row(self, query=""):
        rows = self.client.get(LIST_URL + query).json()["conversations"]
        return next(r for r in rows if r["file"] == self.CAPTURE)

    def test_a_session_rename_titles_its_conversation_and_a_clear_leaves_it(self):
        self._session("s-1", f"--session-id {SID}")
        assert self._rename_session("s-1", "Skills gap").status_code == 200
        row = self._row()
        assert (row["title"], row["live_now"], row["titleable"]) == ("Skills gap", True, True)
        assert self._rename_session("s-1", "").status_code == 200
        assert self._row()["title"] == "Skills gap"

    def test_a_name_given_before_the_id_is_known_is_settled_once_it_is(self):
        from app.webapp.routers.settings import team_os_live

        self._session("s-early")
        assert self._rename_session("s-early", "Skills gap").status_code == 200
        assert titles.conversation_titles() == {}
        self.host["sessions"][-1]["flags"] = f"--resume {SID}"
        asyncio.run(team_os_live.settle_waiting_names(self.cfg))
        assert titles.conversation_titles() == {SID: "Skills gap"}
        assert titles.waiting_names() == {}

    def test_a_session_outside_a_skill_folder_titles_nothing(self, tmp_path):
        self._session("s-out", f"--session-id {SID}", folder=str(tmp_path))
        assert self._rename_session("s-out", "Elsewhere").status_code == 200
        assert titles.conversation_titles() == {} and titles.waiting_names() == {}

    def test_a_conversation_rename_names_the_sessions_on_it_and_a_search_finds_it(self):
        self._session("s-1", f"--resume {SID}")
        body = self.client.post(LIST_URL + "/rename", json={"file": self.CAPTURE, "title": "Ferry"}).json()
        assert (body["session_sync"], self.renamed) == ("synced", [("s-1", "Ferry")])
        assert self._row("?q=ferry")["title"] == "Ferry"
        self.host["down"] = True
        body = self.client.post(LIST_URL + "/rename", json={"file": self.CAPTURE, "title": "Boat"}).json()
        assert body["session_sync"] == "failed"
        assert self._row()["title"] == "Boat"

    def test_live_lists_the_skill_folder_sessions_newest_first(self, tmp_path):
        self._session("s-first", started_at=1)
        self._session("s-second", started_at=2)
        self._session("s-out", folder=str(tmp_path))
        self._session("s-gone")
        self.host["sessions"][-1]["alive"] = False
        body = self.client.get("/api/team-os/live").json()
        assert body["available"] is True
        assert [r["session_id"] for r in body["sessions"]] == ["s-second", "s-first"]

    def test_live_with_the_host_down_is_unknown_not_empty(self):
        self.host["down"] = True
        assert self.client.get("/api/team-os/live").json() == {"available": False, "sessions": []}

    def test_a_live_row_names_the_saved_conversation_the_list_pins(self, monkeypatch):
        """Live now's Pin: the capture the session is on, by the entry the list reads."""
        update_webapp_config(team_os_dir=self.folder)
        state = {"available": True, "rows": []}
        monkeypatch.setattr(board, "read_sessions_state", lambda _path: state)
        self._session("s-saved", f"--resume {SID}", started_at=2)
        self._session("s-new", f"--session-id {OTHER_SID}", started_at=1)

        def _live():
            rows = self.client.get("/api/team-os/live").json()["sessions"]
            return [(row["pin"], row["pin_unknown"]) for row in rows]

        pin, unsaved = _live()
        assert unsaved == (None, False)
        assert (pin[0]["skill"], pin[0]["file"], pin[0]["pinned"]) == ("journal-daily", self.CAPTURE, False)
        url = f"/api/team-os/sources/{pin[0]['source']}/skills/{pin[0]['skill']}/conversations/pin"
        assert self.client.post(url, json={"file": pin[0]["file"], "pinned": True}).status_code == 200
        assert self._row()["pinned"] is True and _live()[0][0]["pinned"] is True
        state["available"] = False
        assert _live()[1] == (None, True), "no hook state: not saved yet cannot be said"
