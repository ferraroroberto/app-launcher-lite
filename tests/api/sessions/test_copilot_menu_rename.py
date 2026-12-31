"""The Coding tab's menu rename names the Copilot session itself, through
Copilot's session store, never by typing into the live terminal."""

from datetime import datetime, timezone

import pytest

from src.session_view.conversation import copilot_name
from src.session_view.reading import transcript_locate

_FOLDER = "79c18133-52bd-4f8f-9260-b33c853158be"
_STARTED = 1_789_682_250.0


@pytest.fixture
def store(monkeypatch, tmp_path):
    """A Copilot session folder made at this session's launch, before any prompt."""
    root = tmp_path / "session-state"
    (root / _FOLDER).mkdir(parents=True)
    project = tmp_path / "proj"
    project.mkdir()
    created = datetime.fromtimestamp(_STARTED + 4, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    (root / _FOLDER / "workspace.yaml").write_text(
        f"id: {_FOLDER}\ncwd: {project}\nname: auto\n  wrapped tail\n"
        f"user_named: false\ncreated_at: {created}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(transcript_locate, "_COPILOT_STATE_DIR", root)
    return root / _FOLDER / "workspace.yaml", str(project)


def _rename(webapp_client, session, title):
    client, _, overrides = webapp_client
    overrides["session"].rename.return_value = dict(session, manual_title=title)
    overrides["session"].list_sessions.return_value = [session]
    resp = client.post(f"/api/claude-code/sessions/{session['session_id']}/rename", json={"title": title})
    assert resp.status_code == 200
    overrides["session"].send_input.assert_not_called()
    return resp.json()["copilot_rename"]


def _session(project, agent="copilot"):
    return {"session_id": "s-cop", "kind": "pty", "agent": agent,
            "project_dir": project, "started_at": _STARTED}


def test_menu_rename_names_the_copilot_session_in_its_store(webapp_client, store):
    yaml, project = store
    assert _rename(webapp_client, _session(project), 'Fix: login "q"') == "named"
    text = yaml.read_text(encoding="utf-8")
    assert 'name: "Fix: login \\"q\\""\nuser_named: true\n' in text
    assert "wrapped tail" not in text and f"id: {_FOLDER}\n" in text


def test_other_agents_and_unmatched_sessions_keep_the_launcher_title_only(webapp_client, store):
    yaml, project = store
    before = yaml.read_text(encoding="utf-8")
    assert _rename(webapp_client, _session(project, agent="claude"), "x") == "not_copilot"
    assert _rename(webapp_client, _session(project + "-elsewhere"), "x") == "no_folder"
    assert _rename(webapp_client, _session(project), "") == "no_title"
    assert yaml.read_text(encoding="utf-8") == before


def test_copilot_gets_the_short_form_of_a_long_name(webapp_client, store, monkeypatch):
    _yaml, project = store
    written = []
    monkeypatch.setattr(copilot_name, "write_name", lambda _path, name: written.append(name) or True)
    assert _rename(webapp_client, _session(project), "x" * 70) == "named"
    assert written == ["x" * 57 + "..."]


def test_a_store_write_error_never_fails_the_rename(webapp_client, store, monkeypatch):
    _yaml, project = store
    def _boom(*_a):
        raise PermissionError("held")
    monkeypatch.setattr(copilot_name, "write_name", _boom)
    assert _rename(webapp_client, _session(project), "x") == "failed"


def test_a_file_without_name_or_user_named_gains_both(tmp_path):
    path = tmp_path / "workspace.yaml"
    path.write_bytes(b"id: a\r\ncwd: b\r\n")
    assert copilot_name.write_name(path, "new")
    assert path.read_bytes() == b'id: a\r\ncwd: b\r\nname: "new"\r\nuser_named: true\r\n'
