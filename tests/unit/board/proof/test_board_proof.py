"""Done lane actions: the per-repo .proof store, the closing-MR link, GET /api/board/proof and the proof judge."""

from __future__ import annotations

import base64
import json
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.webapp.routers import board_owner
from src.board import proof_judge, proof_reports, proof_verdicts, view_refresh
from src.clients import copilot_vision, glab_cli, llm
from src.clients import gitlab as forge

REPORT = "<!doctype html><html><body><h1>walkthrough</h1></body></html>"


@pytest.fixture
def _bypass_gate(monkeypatch):
    """The test client counts as the PC itself, as the outbox route tests do."""
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


def _write_proof(projects, repo, pr, body=REPORT):
    """One PR's report and index row, as ``ui_proof build`` writes them."""
    root = projects / repo / ".proof"
    (root / str(pr)).mkdir(parents=True, exist_ok=True)
    (root / str(pr) / "index.html").write_text(body, encoding="utf-8")
    index_path = root / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    index[str(pr)] = {"title": "t", "branch": "b"}
    index_path.write_text(json.dumps(index), encoding="utf-8")
    return root


@pytest.fixture
def store(tmp_path, webapp_client):
    """The configured projects dir, holding demo-app#21's report in its own .proof."""
    projects = tmp_path / "projects"
    _write_proof(projects, "demo-app", 21)
    _client, app, _overrides = webapp_client
    app.state.webapp_config.projects_dir = str(projects)
    return str(projects)


def _card(number, pr=None, visual_proof=None, repo="demo-app"):
    return {"kind": "issue", "repo": repo, "number": number, "pr": pr, "visual_proof": visual_proof}


def test_a_stored_report_marks_its_issue_available(store):
    (card,) = proof_reports.annotate([_card(5, pr=21)], store)
    assert (card["proof"], card["proof_pr"]) == ("available", 21)
    assert "visual_proof" not in card


def test_a_pr_that_owes_proof_and_has_none_is_missing(store):
    for owed in ("missing", "stale", "failing", "unknown"):
        (card,) = proof_reports.annotate([_card(6, pr=22, visual_proof=owed)], store)
        assert (card["proof"], card["proof_pr"]) == ("missing", 22), owed


def test_an_index_miss_alone_says_nothing_about_a_non_ui_pr(store):
    for pr, line in ((23, None), (23, "fresh"), (23, "n/a"), (None, "missing")):
        (card,) = proof_reports.annotate([_card(7, pr=pr, visual_proof=line)], store)
        assert "proof" not in card, (pr, line)


def test_the_stored_report_wins_over_a_missing_line(store):
    (card,) = proof_reports.annotate([_card(5, pr=21, visual_proof="missing")], store)
    assert card["proof"] == "available"


def test_an_index_row_without_its_file_is_not_available(store):
    (Path(store) / "demo-app" / ".proof" / "21" / "index.html").unlink()
    assert proof_reports.report_path("demo-app", 21, store) is None


def test_no_store_at_all_is_an_empty_index(tmp_path):
    projects = str(tmp_path / "absent")
    assert proof_reports.report_path("demo-app", 21, projects) is None
    assert proof_reports.report_path("demo-app", 21, "") is None
    (card,) = proof_reports.annotate([_card(5, pr=21, visual_proof="missing")], projects)
    assert card["proof"] == "missing"


def test_the_lookup_is_jailed_to_the_repos_proof_folder(store, tmp_path):
    (tmp_path / "secret.html").write_text("x", encoding="utf-8")
    for repo in ("..", "../x", "a/b", "a\b", "", ".", "demo-app/../.."):
        assert proof_reports.report_path(repo, 21, store) is None, repo
    assert proof_reports.report_path("demo-app", True, store) is None
    assert proof_reports.report_path("demo-app", -1, store) is None


def test_a_row_for_another_pr_never_serves_this_ones_page(store):
    root = Path(store) / "demo-app" / ".proof"
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    index["30"] = {}
    (root / "index.json").write_text(json.dumps(index), encoding="utf-8")
    assert proof_reports.report_path("demo-app", 30, store) is None   # no 30/index.html


def test_a_page_that_resolves_outside_the_proof_folder_is_refused(store, tmp_path):
    root = Path(store) / "demo-app" / ".proof"
    outside = tmp_path / "elsewhere" / "40"   # named like the PR, so only the jail refuses it
    outside.mkdir(parents=True)
    (outside / "index.html").write_text("secret", encoding="utf-8")
    link = root / "40"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        import _winapi  # a junction needs no privilege; this branch only runs on Windows
        _winapi.CreateJunction(str(outside), str(link))
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    index["40"] = {}
    (root / "index.json").write_text(json.dumps(index), encoding="utf-8")
    assert proof_reports.report_path("demo-app", 40, store) is None


def test_an_oversized_report_is_refused(store, monkeypatch):
    monkeypatch.setattr(proof_reports, "MAX_REPORT_BYTES", 5)
    assert proof_reports.report_path("demo-app", 21, store) is None


def test_the_index_is_reread_when_it_changes(store):
    assert proof_reports.report_path("demo-app", 22, store) is None
    _write_proof(Path(store), "demo-app", 22)
    assert proof_reports.report_path("demo-app", 22, store) is not None


def test_each_repo_reads_its_own_store(store):
    _write_proof(Path(store), "other-app", 21, body="<p>other</p>")
    mine = proof_reports.report_path("demo-app", 21, store)
    theirs = proof_reports.report_path("other-app", 21, store)
    assert mine != theirs and theirs.read_text(encoding="utf-8") == "<p>other</p>"


# --- the closing-MR link ----------------------------------------------------

def _mr(number, body, merged_at, repo="demo-app"):
    return {"iid": number, "description": body, "merged_at": merged_at,
            "web_url": f"https://gitlab.com/o/{repo}/-/merge_requests/{number}",
            "references": {"full": f"o/{repo}!{number}"}}


def _issue(number, closed_at, repo="demo-app"):
    return {"iid": number, "title": "t", "web_url": "u", "updated_at": closed_at,
            "closed_at": closed_at, "labels": [], "references": {"full": f"o/{repo}#{number}"}}


def _glab_answering(monkeypatch, *, issues, mrs):
    def fake_run(argv, **kwargs):
        path = argv[argv.index("api") + 1]
        rows = mrs if "/merge_requests?" in path else issues
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(rows), stderr="")

    monkeypatch.setattr(glab_cli.subprocess, "run", fake_run)


def test_the_report_is_served_with_a_scriptless_policy(webapp_client, _bypass_gate, store):
    client, _app, _overrides = webapp_client
    res = client.get("/api/board/proof/demo-app/21")
    assert res.status_code == 200 and res.text == REPORT
    assert res.headers["content-type"].startswith("text/html")
    assert res.headers["cache-control"] == "no-store"
    assert res.headers["x-content-type-options"] == "nosniff"
    csp = res.headers["content-security-policy"]
    assert csp.startswith("sandbox;") and "default-src 'none'" in csp


def test_a_missing_report_is_a_404(webapp_client, _bypass_gate, store):
    client, _app, _overrides = webapp_client
    assert client.get("/api/board/proof/demo-app/99").status_code == 404
    assert client.get("/api/board/proof/..%2F/21").status_code == 404
    assert client.get("/api/board/proof/demo-app/notanumber").status_code == 422


def test_off_the_tailnet_the_report_is_not_reachable(webapp_client, store):
    client, _app, _overrides = webapp_client
    assert client.get("/api/board/proof/demo-app/21").status_code == 403


def test_the_report_route_is_a_passkey_route():
    from src import middleware
    assert middleware._terminal_guard_level("/api/board/proof/demo-app/21") == "passkey"


def test_api_done_annotates_the_days_cards(webapp_client, store, monkeypatch):
    client, app, _overrides = webapp_client
    app.state.webapp_config.gitlab_group = "o"
    day = date.today() - timedelta(days=2)
    noon = datetime.combine(day, datetime.min.time()).astimezone().replace(hour=12)
    stamp = noon.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    _glab_answering(monkeypatch, issues=[_issue(5, stamp), _issue(6, stamp), _issue(7, stamp)], mrs=[
        _mr(21, "Closes #5", stamp), _mr(22, "Closes #6\nVISUAL_PROOF=missing", stamp),
        _mr(23, "Closes #7", stamp)])
    items = client.get("/api/board/done?days_back=2").json()["items"]
    assert {i["number"]: i.get("proof") for i in items} == {5: "available", 6: "missing", 7: None}
    assert {i["number"]: i.get("proof_pr") for i in items}[5] == 21


# --- The proof judge and its verdicts -----------------------------------------

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
JUDGED_ISSUE = "## What\n\n- [ ] not a criterion\n\n## Acceptance criteria\n\n- [ ] Toast shows\n- [x] Row has a button\n"
CLEAN = '{"criteria": [], "doubts": [], "summary": "fine"}'


def _page(legs=("phone · light", "desktop · dark")):
    """A report shaped like ``ui_proof``'s page: one criterion section, before/after per leg."""
    pairs = "".join(
        f'<h3>{leg}</h3><div class="pair"><figure><img alt="before" src="data:image/png;base64,{PNG}">'
        f'</figure><figure><img alt="after" src="data:image/png;base64,{PNG}"></figure></div>'
        for leg in legs)
    return (f"<!doctype html><html><body><main><h1>Toast change</h1><p class=\"ok\">Layout lint: clean</p>"
            f"<section><h2>The toast shows</h2>{pairs}</section></main></body></html>")


@pytest.fixture
def judged_store(store, monkeypatch):
    """demo-app!21 holds a two-leg report; glab answers the MR and the issue."""
    _write_proof(Path(store), "demo-app", 21, _page())
    monkeypatch.setattr(forge, "mr_facts", lambda group, repo, mr, host="": {
        "additions": 188, "deletions": 4, "body": "x\n`GATE-RESULT: PASS`\nCloses #5"})
    monkeypatch.setattr(forge, "issue_body", lambda group, repo, n, host="": JUDGED_ISSUE)
    return store


def _ask(reply):
    calls = []

    def ask(*args, **kwargs):
        calls.append((args, kwargs))
        if isinstance(reply, Exception):
            raise reply
        return reply
    return ask, calls


def _cfg(projects, hub="http://hub"):
    return type("Cfg", (), {"projects_dir": projects, "gitlab_group": "o", "gitlab_host": "",
                            "llm_hub_url": hub, "copilot_model": "some-model"})()


def _judge(store, ask_hub=None, ask_copilot=None, hub="http://hub", pr=21):
    return proof_judge.judge(_cfg(store, hub), "demo-app", 5, pr, ask_hub=ask_hub, ask_copilot=ask_copilot)


def test_the_report_parser_reads_screenshots_and_their_legs():
    report = proof_judge.parse_report(_page())
    assert report.title == "Toast change"
    assert [(s.phase, s.leg) for s in report.shots] == [
        ("before", "phone light"), ("after", "phone light"),
        ("before", "desktop dark"), ("after", "desktop dark")]
    assert {s.section for s in report.shots} == {"The toast shows"}
    assert proof_judge.matrix(report.shots) == "phone and desktop, light and dark"


def test_criteria_come_from_the_acceptance_checklist_and_gate_from_the_mr_body():
    assert proof_judge.acceptance_criteria(JUDGED_ISSUE) == ["Toast shows", "Row has a button"]
    assert proof_judge.acceptance_criteria("- [ ] only one") == ["only one"]
    assert proof_judge.gate_result("GATE-RESULT: fail") == "FAIL"
    assert proof_judge.gate_result("no line") is None


def test_a_clean_hub_reply_is_ok_with_the_facts_read(judged_store):
    ask, calls = _ask('```json\n{"criteria": [{"criterion": "Toast shows", "met": true},'
                      ' {"criterion": "docs", "met": null}], "doubts": [], "summary": "Matches."}\n```')
    unused, copilot_calls = _ask(CLEAN)
    verdict = _judge(judged_store, ask_hub=ask, ask_copilot=unused)
    assert verdict["state"] == "ok"
    assert (verdict["criteria_met"], verdict["criteria_total"], verdict["summary"]) == (1, 1, "Matches.")
    assert (verdict["shots"], verdict["gate"], verdict["additions"], verdict["deletions"]) == (4, "PASS", 188, 4)
    (args, kwargs), = calls
    # Only the after screenshots go to the model, through the image-capable route.
    assert args[1] == proof_judge.JUDGE_MODEL and args[4] == [PNG, PNG]
    assert "- Toast shows" in args[3] and "not a criterion" not in args[3]
    assert copilot_calls == []


def test_with_no_hub_copilot_reads_the_screenshots(judged_store):
    hub, hub_calls = _ask(CLEAN)
    ask, calls = _ask(CLEAN)
    assert _judge(judged_store, ask_hub=hub, ask_copilot=ask, hub="")["state"] == "ok"
    (args, kwargs), = calls
    assert args[0].startswith(proof_judge.SYSTEM_PROMPT) and "- Toast shows" in args[0]
    assert args[1] == [PNG, PNG] and kwargs["model"] == "some-model"
    assert hub_calls == []


def test_a_hub_without_the_image_model_goes_to_copilot_with_its_reason(judged_store):
    ask, calls = _ask(CLEAN)
    skipped = _ask(llm.LlmSkipped("the hub serves no model for it (wants 'claude_sonnet')"))[0]
    assert _judge(judged_store, ask_hub=skipped, ask_copilot=ask)["state"] == "ok"
    assert len(calls) == 1
    none = _ask(llm.LlmSkipped("the hub serves no model for it"))[0]
    verdict = _judge(judged_store, ask_hub=none, ask_copilot=lambda *a, **k: (_ for _ in ()).throw(
        proof_judge.copilot_vision.CopilotVisionError("no auth")))
    assert verdict["state"] == "not_judged" and "no model for it" in verdict["reason"]


def test_a_hub_that_does_not_answer_falls_back_to_copilot(judged_store):
    ask, calls = _ask(CLEAN)
    down = _ask(llm.LlmError("local-llm-hub unreachable", status=503))[0]
    assert _judge(judged_store, ask_hub=down, ask_copilot=ask)["state"] == "ok"
    assert len(calls) == 1


def test_a_doubt_or_an_unmet_criterion_is_a_doubt(judged_store):
    ask, _ = _ask('{"criteria": [{"criterion": "Toast shows", "met": false, "note": "absent"}],'
                  ' "doubts": ["Faint fragment on the phone shot"], "summary": "s"}')
    verdict = _judge(judged_store, ask_hub=ask)
    assert verdict["state"] == "doubt"
    assert verdict["doubts"] == ["Faint fragment on the phone shot", "Not met: Toast shows (absent)"]


def test_no_model_path_is_not_judged_with_each_reason(judged_store, monkeypatch):
    down = _ask(llm.LlmError("local-llm-hub unreachable", status=503))[0]
    failed = _ask(copilot_vision.CopilotVisionError("copilot exited 1: no auth"))[0]
    verdict = _judge(judged_store, ask_hub=down, ask_copilot=failed)
    assert verdict["state"] == "not_judged" and verdict["shots"] == 4
    assert verdict["reason"] == ("the model hub did not answer (unreachable), "
                                 "and Copilot did not answer (copilot exited 1: no auth)")
    monkeypatch.setattr(copilot_vision, "copilot_exe", lambda: None)
    assert _judge(judged_store, hub="")["reason"] == (
        "no model can read the screenshots: no model hub is set or found, and Copilot is not installed")
    assert _judge(judged_store, ask_hub=_ask("I think it looks great!")[0])["reason"] == (
        "the model's reply was not a verdict")


def test_no_report_no_screenshots_or_no_gitlab_is_not_judged(judged_store, monkeypatch):
    ask, calls = _ask("{}")
    assert _judge(judged_store, ask_hub=ask, pr=99)["reason"] == "the proof report could not be found"
    _write_proof(Path(judged_store), "demo-app", 21, "<html><h1>no shots</h1></html>")
    assert _judge(judged_store, ask_hub=ask)["reason"] == "the proof report holds no after screenshots"

    def glab_down(*_a, **_k):
        raise forge.GlabError("offline")
    monkeypatch.setattr(forge, "issue_body", glab_down)
    assert _judge(judged_store, ask_hub=ask)["reason"] == "GitLab could not be read"
    assert calls == []


def test_mr_facts_sums_the_diff_lines_and_reads_the_description(monkeypatch):
    diffs = [{"diff": "@@ -1,2 +1,3 @@\n line\n-old\n+new\n+more\n"}, {"diff": "+++ b/x\n--- a/x\n-gone\n"}]

    def fake_run(argv, **kwargs):
        path = argv[argv.index("api") + 1]
        rows = diffs if "/diffs?" in path else {"iid": 21, "description": "GATE-RESULT: PASS"}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(rows), stderr="")

    monkeypatch.setattr(glab_cli.subprocess, "run", fake_run)
    assert forge.mr_facts("o", "demo-app", 21) == {
        "additions": 2, "deletions": 2, "body": "GATE-RESULT: PASS"}
    diffs[:] = [{"diff": "+x"}] * 100   # a full page may hide more files: size unknown
    assert forge.mr_facts("o", "demo-app", 21)["additions"] is None


@pytest.fixture
def inline_worker(monkeypatch):
    """The judge's worker runs each pass in the calling thread."""
    monkeypatch.setattr(proof_judge, "_worker", proof_judge._Worker(spawn=lambda target: target()))


def test_judging_writes_nothing_under_the_proof_folder(judged_store, inline_worker, monkeypatch):
    monkeypatch.setattr(llm, "ask_with_images", _ask('{"criteria": [], "doubts": ["d"]}')[0])
    folder = Path(judged_store) / "demo-app" / ".proof"
    before = {p: p.stat().st_mtime_ns for p in folder.rglob("*")}
    proof_judge.start(_cfg(judged_store), [_card(5, pr=21)])
    assert proof_verdicts.get("demo-app", 21)["state"] == "doubt"
    assert {p: p.stat().st_mtime_ns for p in folder.rglob("*")} == before


def test_start_judges_each_stored_proof_once(judged_store, inline_worker, monkeypatch):
    ask, calls = _ask(CLEAN)
    monkeypatch.setattr(llm, "ask_with_images", ask)
    cards = [_card(5, pr=21), _card(6, pr=22), _card(7)]
    proof_judge.start(_cfg(judged_store), cards)
    assert proof_verdicts.get("demo-app", 21)["state"] == "ok"
    assert proof_verdicts.get("demo-app", 22) is None
    proof_judge.start(_cfg(judged_store), cards)
    assert len(calls) == 1


def test_cards_handed_in_while_the_worker_runs_wait_for_its_next_pass():
    spawned, passes = [], []
    worker = proof_judge._Worker(spawn=spawned.append)
    assert worker.submit([_card(5, pr=21)], passes.append) is True
    assert worker.submit([_card(5, pr=21), _card(6, pr=22)], passes.append) is False
    spawned[0]()
    assert [[c["pr"] for c in batch] for batch in passes] == [[21, 22]]


def test_a_not_judged_verdict_is_retried_after_an_hour_at_most_three_times():
    row = {"state": "not_judged", "attempts": 1, "judged_ts": 1000.0}
    assert not proof_verdicts.is_due(row, now=1000.0 + proof_verdicts.RETRY_AFTER_S - 1)
    assert proof_verdicts.is_due(row, now=1000.0 + proof_verdicts.RETRY_AFTER_S)
    assert not proof_verdicts.is_due({**row, "attempts": 3}, now=1e12)
    assert not proof_verdicts.is_due({"state": "ok"}) and proof_verdicts.is_due(None)


def test_the_refresh_starts_the_judge_with_todays_done(monkeypatch):
    seen = []
    monkeypatch.setattr(view_refresh, "start_side_sweeps", lambda cfg: None)
    monkeypatch.setattr(forge, "refresh", lambda group, host="": {"done": [_card(5, pr=21)]})
    monkeypatch.setattr(proof_judge, "start", lambda cfg, cards: seen.append(cards))
    view_refresh.refresh_all(_cfg("p"))
    assert seen == [[_card(5, pr=21)]]


def test_the_board_poll_shows_verdicts_and_never_starts_a_judge(webapp_client, store, monkeypatch):
    client, _app, _overrides = webapp_client
    proof_verdicts.put("demo-app", 21, {"state": "doubt", "doubts": ["d"], "shots": 8})
    started = []
    monkeypatch.setattr(proof_judge, "start", lambda *a: started.append(a))
    monkeypatch.setitem(forge._cache, "done", [{**_card(5, pr=21), "title": "t", "url": "u"}])
    done = client.get("/api/board").json()["columns"]["done"]
    assert done[0]["verdict"] == {"state": "doubt", "doubts": ["d"], "shots": 8}
    assert started == []


def test_the_board_reads_the_record_the_lane_judge_writes():
    """The copilot tree is not importable here, so its constants are read as text."""
    judge = Path(__file__).parents[4] / "copilot" / "skills" / "_lib" / "ui_proof" / "judge.py"
    source = judge.read_text(encoding="utf-8")
    for line in (f'RECORD_NAME = "{proof_reports.JUDGE_RECORD_NAME}"',
                 f"MAX_DOUBT_ROUNDS = {proof_reports.MAX_DOUBT_ROUNDS}",
                 f'"{proof_verdicts.DOUBT_UNRESOLVED}"'):
        assert line in source


def test_looks_fine_is_remembered_and_only_on_a_doubt(webapp_client, _bypass_gate, store):
    client, _app, _overrides = webapp_client
    assert client.post("/api/board/proof/demo-app/21/accept").status_code == 404
    proof_verdicts.put("demo-app", 21, {"state": "doubt", "doubts": ["d"]})
    res = client.post("/api/board/proof/demo-app/21/accept")
    assert res.status_code == 200 and res.json()["verdict"]["accepted_at"]
    assert proof_verdicts.get("demo-app", 21)["accepted_at"] == res.json()["verdict"]["accepted_at"]
    proof_verdicts.put("demo-app", 22, {"state": "ok"})
    assert client.post("/api/board/proof/demo-app/22/accept").status_code == 404


@pytest.mark.parametrize("record, state, merge_record", [
    (None, "doubt", None),                                     # no lane judged it
    (["doubt"], "doubt", None),                                # still inside the cap
    (["doubt", "not_judged", "doubt", "doubt"], "doubt-unresolved", None),
    (["doubt", "doubt", "doubt", "disputed"], "doubt", None),  # the lane's evidence
    ("{", "doubt", "unknown"),
])
def test_a_doubt_the_lane_merged_over_is_shown_as_unresolved(store, record, state, merge_record):
    if record is not None:
        text = record if isinstance(record, str) else json.dumps({"rounds": [{"state": s} for s in record]})
        (Path(store) / "demo-app" / ".proof" / "21" / "judge.json").write_text(text, encoding="utf-8")
    proof_verdicts.put("demo-app", 21, {"state": "doubt", "doubts": ["d"]})
    (card,) = proof_judge.annotate([_card(5, pr=21)], store)
    assert (card["verdict"]["state"], card["verdict"].get("merge_record")) == (state, merge_record)
    assert proof_verdicts.get("demo-app", 21)["state"] == "doubt"    # so Looks fine still answers it


def test_looks_fine_is_a_passkey_route():
    from src import middleware
    assert middleware._terminal_guard_level("/api/board/proof/demo-app/21/accept") == "passkey"


@pytest.mark.parametrize("reply, state, field", [
    ('{"criteria": [], "doubts": [], "summary": "fine"}', "ok", None),
    ('{"criteria": [], "doubts": ["Clipped label on the phone shot"]}', "doubt", "doubts"),
    ("not json", "not_judged", "reason"),
])
def test_the_judge_route_judges_before_merge_and_stores_it(
        webapp_client, _bypass_gate, judged_store, monkeypatch, reply, state, field):
    client, app, _overrides = webapp_client
    app.state.webapp_config.llm_hub_url = "http://hub"
    monkeypatch.setattr(llm, "ask_with_images", _ask(reply)[0])
    res = client.post("/api/board/proof/demo-app/21/judge", json={"issue": 5})
    assert res.status_code == 200 and res.json()["state"] == state
    if field:
        assert res.json()["verdict"][field]
    assert proof_verdicts.get("demo-app", 21)["state"] == state


def test_a_verdict_judged_before_merge_is_not_judged_again_on_done(
        webapp_client, _bypass_gate, judged_store, inline_worker, monkeypatch):
    client, app, _overrides = webapp_client
    app.state.webapp_config.llm_hub_url = "http://hub"
    ask, calls = _ask('{"criteria": [], "doubts": ["d"]}')
    monkeypatch.setattr(llm, "ask_with_images", ask)
    assert client.post("/api/board/proof/demo-app/21/judge", json={"issue": 5}).json()["state"] == "doubt"
    proof_judge.start(_cfg(judged_store), [_card(5, pr=21)])
    assert len(calls) == 1


def test_the_judge_route_takes_only_this_pc_and_wants_an_issue(
        webapp_client, _bypass_gate, store, monkeypatch):
    client, _app, _overrides = webapp_client
    assert client.post("/api/board/proof/demo-app/21/judge", json={}).status_code == 400
    # The auth gate still passes this client, so the refusal is the route's own.
    monkeypatch.setattr(board_owner, "is_pc_itself", lambda host, headers: False)
    assert client.post("/api/board/proof/demo-app/21/judge", json={"issue": 5}).status_code == 403
    assert proof_verdicts.get("demo-app", 21) is None
