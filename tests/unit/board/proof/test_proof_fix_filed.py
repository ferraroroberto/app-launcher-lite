"""File a fix from a Done row's proof doubt: the chief hears of it, the issue
carries the fleet defaults, and a Done row whose doubts are handled leaves the
Board.

The chief inbox is the conftest's ``tmp_path`` one; the canonical-instance fact
is faked at its seam, and GitLab at ``forge.create_issue``, except the last
test, which fakes ``glab`` itself.
"""

from __future__ import annotations

import json

import pytest

from src import instance_role
from src.board.proof import proof_verdicts
from src.clients import gitlab as forge
from src.clients import glab_cli

ISSUE_URL = "https://gitlab.example.invalid/grp/demo-app/-/issues/77"


@pytest.fixture
def filing(tmp_path, webapp_client, monkeypatch):
    """demo-app#5, closed by MR 21, with a doubt on file. Yields ``(client, filed, inbox)``."""
    client, app, _overrides = webapp_client
    projects = tmp_path / "projects"
    (projects / "demo-app" / ".proof" / "21").mkdir(parents=True)
    (projects / "demo-app" / ".proof" / "21" / "index.html").write_text("<p>r</p>", encoding="utf-8")
    (projects / "demo-app" / ".proof" / "index.json").write_text(json.dumps({"21": {}}), encoding="utf-8")
    app.state.webapp_config.projects_dir = str(projects)
    proof_verdicts.put("demo-app", 21, {"state": "doubt", "doubts": ["d1", "d2"]})
    monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (True, "canonical"))
    filed: list = []

    def fake_create(group, repo, title, body, host="", labels=()):
        filed.append({"repo": repo, "title": title, "body": body, "labels": list(labels)})
        return ISSUE_URL

    monkeypatch.setattr(forge, "create_issue", fake_create)
    monkeypatch.setitem(forge._cache, "done", [
        {"kind": "issue", "repo": "demo-app", "number": 5, "pr": 21, "title": "t", "url": "u"},
    ])
    yield client, filed, tmp_path / "chief-inbox"


def _file(client, title="Board: fix the faint fragment"):
    return client.post("/api/board/issues/file", json={
        "repo": "demo-app", "title": title, "body": "Why.",
        "proof": {"pr": 21, "issue": 5},
    })


def _events(inbox):
    return [json.loads(p.read_text("utf-8")) for p in sorted(inbox.glob("*.json"))] if inbox.exists() else []


def _done(client):
    return client.get("/api/board").json()["columns"]["done"]


def test_a_filed_fix_reaches_the_chief_carries_the_defaults_and_clears_the_row(filing):
    client, filed, inbox = filing
    assert [c["number"] for c in _done(client)] == [5]
    res = _file(client)
    assert res.status_code == 200, res.text
    assert res.json()["number"] == 77 and res.json()["chief"] == "sent"
    assert filed[0]["labels"] == ["bug"]
    (event,) = _events(inbox)
    assert (event["kind"], event["repo"], event["number"]) == ("fix-filed", "demo-app", 77)
    assert (event["source_repo"], event["source_issue"], event["source_pr"]) == ("demo-app", 5, 21)
    assert proof_verdicts.get("demo-app", 21)["filed"]["ref"] == "demo-app#77"
    # Every doubt has its outcome, so the row is gone, poll after poll.
    assert _done(client) == [] and _done(client) == []


def test_a_row_set_aside_as_looks_fine_leaves_the_board_too(filing):
    client, _filed, _inbox = filing
    proof_verdicts.accept("demo-app", 21)
    assert _done(client) == []


def test_a_proof_fix_title_over_72_characters_is_refused_and_nothing_is_filed(filing):
    client, filed, inbox = filing
    assert _file(client, "x" * 73).status_code == 400
    assert filed == [] and _events(inbox) == []


def test_a_failed_filing_leaves_the_doubt_open_and_says_why(filing, monkeypatch):
    client, _filed, inbox = filing

    def broken(*_a, **_k):
        raise forge.GlabError("403 Forbidden")

    monkeypatch.setattr(forge, "create_issue", broken)
    res = _file(client)
    assert res.status_code == 502 and "403 Forbidden" in res.json()["detail"]
    assert "filed" not in proof_verdicts.get("demo-app", 21)
    assert _events(inbox) == []
    assert [c["number"] for c in _done(client)] == [5]


def test_a_plain_filing_touches_no_row_and_tells_no_chief(filing):
    client, filed, inbox = filing
    res = client.post("/api/board/issues/file", json={"repo": "demo-app", "title": "y" * 100})
    assert res.status_code == 200 and filed[0]["labels"] == []
    assert _events(inbox) == [] and "filed" not in proof_verdicts.get("demo-app", 21)


def test_gitlab_gets_the_labels_and_the_number_is_read_from_the_url(monkeypatch):
    sent: list = []

    def fake_run(args, **kwargs):
        if "--method" not in args:
            return json.dumps({"id": 4})
        sent.append(json.loads(kwargs["stdin_text"]))
        return json.dumps({"web_url": ISSUE_URL})

    monkeypatch.setattr(glab_cli, "run", fake_run)
    assert forge.create_issue("grp", "tool", "T", "B", labels=("bug",)) == ISSUE_URL
    assert (sent[0]["labels"], sent[0]["assignee_ids"]) == ("bug", [4])
    assert forge.issue_number_from_url(ISSUE_URL) == 77
    assert forge.issue_number_from_url("https://gitlab.example.invalid/grp/tool/-/work_items/8") == 8
    assert forge.issue_number_from_url("https://gitlab.example.invalid/grp/tool/-/merge_requests/3") is None
