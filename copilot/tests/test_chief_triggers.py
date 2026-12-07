"""`chief_ops.py drain` queue triggers (stdlib unittest): a label, a red default-branch pipeline and a
schedule each add exactly one plan row carrying `trigger`, only behind their own switch, only for
owner-authored issues with no owner-check label, and never twice for the same event.

Run:  python -m unittest discover -s tests -v

No launcher and no `glab`: the launcher transport, the issue fetch, the owner read and every CI reader
are replaced, and the plan and ledger are real files in a temporary state folder.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_lib"))

import chief_plan  # noqa: E402
from owner_check import github as forge  # noqa: E402

from chief import drain, launcher, triggers  # noqa: E402

OWNER = "the-owner"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def _issue(repo: str, number: int, labels: tuple = (), author: object = OWNER, title: str = "work") -> dict:
    return {"number": number, "title": title, "body": "plain issue",
            "author": {"login": author} if author else None,
            "labels": [{"name": name} for name in labels], "repository": {"name": repo}}


def _on(**extra: object) -> dict:
    return {"auto_drain": True, "trigger_label": False, "trigger_label_name": "chief-queue",
            "trigger_ci": False, "trigger_schedule": False, "trigger_schedules": [], **extra}


def _ledger(events: tuple = (), marks: object = None) -> dict:
    return {"version": 1, "refs": {}, "events": {event: {"ref": "x#1", "at": "2026-12-01T00:00:00Z"}
                                                 for event in events}, "marks": marks or {}}


def _collect(settings: object, issues: list, taken: object = None, ledger: object = None,
             now: datetime = NOW, unread: tuple = (), dry_run: bool = False, owner: object = None):
    return triggers.collect(settings, issues, set(unread), dict(taken or {}), ledger or _ledger(), now, dry_run,
                            owner or (lambda: OWNER))


def _local(day_offset: int, hour: int, minute: int) -> datetime:
    base = NOW.astimezone()
    return datetime(base.year, base.month, base.day, hour, minute).astimezone() + timedelta(days=day_offset)


class SwitchTests(unittest.TestCase):
    labelled = [_issue("app-a", 1, labels=("chief-queue",))]

    def test_off_missing_or_unreadable_queues_nothing(self) -> None:
        for name, settings in (("all off", _on()), ("missing keys", {"auto_drain": True}),
                               ("unreadable", None), ("non-boolean", _on(trigger_label="yes"))):
            picked = _collect(settings, self.labelled)
            self.assertFalse(picked.adds or picked.events, f"{name}: {picked.adds}")

    def test_each_off_state_says_why_except_a_plain_off(self) -> None:
        self.assertIn("DRAIN_TRIGGER_LABEL=off reason=settings-unreadable", _collect(None, []).lines)
        self.assertEqual(_collect(_on(), []).lines, [])
        self.assertTrue(any("setting-missing" in line for line in _collect({"auto_drain": True}, []).lines))

    def test_an_empty_label_name_queues_nothing_and_says_so(self) -> None:
        picked = _collect(_on(trigger_label=True, trigger_label_name=""), self.labelled)
        self.assertFalse(picked.adds)
        self.assertTrue(any("label-name-unreadable" in line for line in picked.lines))

    def test_an_unreadable_owner_queues_nothing_and_says_so(self) -> None:
        def unread() -> str:
            raise forge.GhError("HTTP 401")

        picked = _collect(_on(trigger_label=True, trigger_schedule=True), self.labelled, owner=unread)
        self.assertFalse(picked.adds or picked.marks)
        self.assertEqual([line.split(" ")[0] for line in picked.lines],
                         ["DRAIN_TRIGGER_LABEL=unknown", "DRAIN_TRIGGER_SCHEDULE=unknown"])
        self.assertIn("owner-unreadable (HTTP 401)", picked.lines[0])

    def test_the_owner_is_read_only_when_a_trigger_needs_it(self) -> None:
        reads: list = []
        _collect(_on(trigger_ci=False), self.labelled, owner=lambda: reads.append(1) or OWNER)
        self.assertEqual(reads, [])
        _collect(_on(trigger_label=True, trigger_schedule=True), [], owner=lambda: reads.append(1) or OWNER)
        self.assertEqual(reads, [1])


class LabelTests(unittest.TestCase):
    def test_only_an_eligible_labelled_issue_is_queued(self) -> None:
        issues = [
            _issue("app-a", 1, labels=("chief-queue",), title="queue me\nplease"),
            _issue("app-a", 2, labels=("Chief-Queue",), author="stranger"),
            _issue("app-a", 3, labels=("chief-queue", "needs-owner")),
            _issue("app-a", 4, labels=("chief-queue", "needs-validation")),
            _issue("app-a", 5, labels=("chief-queue", "audit-meta")),
            _issue("app-a", 6, labels=("chief-queue",)),
            _issue("app-a", 7, labels=("chief-queue",)),
            _issue("app-a", 9, labels=("enhancement",)),
            _issue("app-a", 10, labels=("chief-queue",), author=None),
        ]
        picked = _collect(_on(trigger_label=True), issues, taken={"app-a#6": ""},
                          ledger=_ledger(events=("label:app-a#7",)))
        skips = dict(picked.skips)
        self.assertEqual([a["ref"] for a in picked.adds], ["app-a#1"])
        self.assertEqual((picked.adds[0]["trigger"], picked.adds[0]["model"], picked.adds[0]["title"],
                          picked.adds[0]["kind"]), ("label", None, "queue me please", triggers.ISSUE_KIND))
        self.assertEqual(list(picked.events), ["label:app-a#1"])
        self.assertEqual(skips["app-a#2"], "not-owner-authored trigger=label")
        self.assertEqual(skips["app-a#10"], "author-unknown trigger=label")
        self.assertEqual(skips["app-a#3"], "label-needs-owner trigger=label")
        self.assertEqual(skips["app-a#4"], "label-needs-validation trigger=label")
        self.assertEqual(skips["app-a#5"], "label-audit-meta trigger=label")
        self.assertEqual(skips["app-a#6"], "in-plan trigger=label")
        self.assertEqual(skips["app-a#7"], "removed-from-plan trigger=label")
        self.assertNotIn("app-a#9", skips)


class ScheduleTests(unittest.TestCase):
    due = _local(0, 9, 30)
    entry = {"every": "daily", "at": "09:30", "ref": "app-a#20", "brief": "C:/briefs/b.md"}
    issues = [_issue("app-a", 20), _issue("app-a", 21, author="stranger"), _issue("app-a", 22, labels=("needs-owner",))]
    since = due - timedelta(minutes=5)
    now = due + timedelta(minutes=5)
    marks = {triggers.MARK_SCHEDULE: since.astimezone(timezone.utc).isoformat()}

    def _run(self, entries: object, **kw: object):
        return _collect(_on(trigger_schedule=True, trigger_schedules=entries), self.issues, **kw)

    def test_the_first_pass_only_arms(self) -> None:
        picked = self._run([self.entry], now=self.now)
        self.assertFalse(picked.adds)
        self.assertTrue(picked.marks.get(triggers.MARK_SCHEDULE))
        self.assertIn("DRAIN_TRIGGER_SCHEDULE=armed reason=first-pass", picked.lines)

    def test_a_due_entry_queues_once_with_its_brief(self) -> None:
        picked = self._run([self.entry], ledger=_ledger(marks=self.marks), now=self.now)
        self.assertEqual([a["ref"] for a in picked.adds], ["app-a#20"])
        self.assertEqual((picked.adds[0]["trigger"], picked.adds[0]["brief"]), ("schedule", "C:/briefs/b.md"))
        self.assertEqual(len(picked.events), 1)
        event = next(iter(picked.events))
        self.assertTrue(event.startswith("schedule:app-a#20:"))
        again = self._run([self.entry], ledger=_ledger(events=(event,), marks=self.marks), now=self.now)
        self.assertFalse(again.adds)
        self.assertEqual(dict(again.skips)["app-a#20"], "removed-from-plan trigger=schedule")

    def test_an_entry_not_due_since_the_last_pass_queues_nothing(self) -> None:
        later = {triggers.MARK_SCHEDULE: self.now.astimezone(timezone.utc).isoformat()}
        picked = self._run([self.entry], ledger=_ledger(marks=later), now=self.now + timedelta(hours=1))
        self.assertFalse(picked.adds or picked.skips)
        picked = self._run([self.entry], ledger=_ledger(marks=later), now=self.now + timedelta(days=1))
        self.assertEqual([a["ref"] for a in picked.adds], ["app-a#20"])

    def test_a_long_gap_queues_the_entry_once(self) -> None:
        week = {triggers.MARK_SCHEDULE: (self.now - timedelta(days=40)).astimezone(timezone.utc).isoformat()}
        picked = self._run([self.entry], ledger=_ledger(marks=week), now=self.now)
        self.assertEqual(len(picked.adds), 1)
        self.assertEqual(len(picked.events), triggers.SCHEDULE_LOOKBACK_DAYS + 1)

    def test_a_weekday_entry_falls_due_only_on_its_weekday(self) -> None:
        weekday = triggers.WEEKDAYS[self.due.weekday()]
        other = triggers.WEEKDAYS[(self.due.weekday() + 1) % 7]
        self.assertEqual(triggers.due_times({"every": weekday, "at": "09:30"}, self.since, self.now), [self.due])
        self.assertEqual(triggers.due_times({"every": other, "at": "09:30"}, self.since, self.now), [])

    def test_a_bad_foreign_gated_or_unreadable_entry_queues_nothing(self) -> None:
        bad = [{"every": "someday", "at": "09:30", "ref": "app-a#20"}, {"every": "daily", "at": "9:30", "ref": "app-a#20"},
               {"every": "daily", "at": "09:30", "ref": "not a ref"}, "a string",
               {"every": "daily", "at": "09:30", "ref": "app-a#21"}, {"every": "daily", "at": "09:30", "ref": "app-a#22"},
               {"every": "daily", "at": "09:30", "ref": "app-a#99"}, {"every": "daily", "at": "09:30", "ref": "gone#3"}]
        picked = self._run(bad, ledger=_ledger(marks=self.marks), now=self.now, unread=("gone",))
        reasons = [reason for _, reason in picked.skips]
        skips = dict(picked.skips)
        self.assertFalse(picked.adds)
        self.assertEqual(reasons.count("entry-unreadable trigger=schedule"), 4, reasons)
        self.assertEqual(skips["app-a#21"], "not-owner-authored trigger=schedule")
        self.assertEqual(skips["app-a#22"], "label-needs-owner trigger=schedule")
        self.assertEqual(skips["app-a#99"], "issue-not-open trigger=schedule")
        self.assertEqual(skips["gone#3"], "fetch-error trigger=schedule")

    def test_an_unreadable_schedule_list_says_so(self) -> None:
        picked = self._run("nope", ledger=_ledger(marks=self.marks), now=self.now)
        self.assertTrue(any("schedules-unreadable" in line for line in picked.lines))


def _run(rid: int, status: str) -> dict:
    return {"id": rid, "status": status, "web_url": f"https://gitlab.example/o/r/-/pipelines/{rid}"}


class _Ci:
    def __init__(self, runs: object = None, fail_repos: tuple = (), repos: object = None,
                 open_fails: bool = False, unread: object = None) -> None:
        self.runs = runs or {}
        self.fail_repos = set(fail_repos)
        self.repos = repos
        self.unread = unread or {}
        self.opened: list = []
        self.reads = 0
        self.open_fails = open_fails

    def list_repos(self) -> tuple:
        if isinstance(self.repos, Exception):
            raise self.repos
        return (self.repos if self.repos is not None else {name: "main" for name in self.runs}), self.unread

    def runs_of(self, repo: str, branch: str) -> list:
        self.reads += 1
        if repo in self.fail_repos:
            raise forge.GhError("HTTP 502")
        return self.runs.get(repo, [])

    def open_issue(self, repo: str, branch: str, streak: dict) -> dict:
        if self.open_fails:
            raise forge.GhError("label refused")
        self.opened.append((repo, branch))
        return {"number": 100 + len(self.opened), "title": f"{branch} is red", "repository": {"name": repo}}


def _ci(ci: _Ci, open_issues: tuple = (), taken: object = None, seen: tuple = (), last: object = None,
        now: datetime = NOW, dry_run: bool = False):
    picked = triggers.Picked()
    triggers.select_ci({triggers._ref(i).lower(): i for i in open_issues}, dict(taken or {}), set(seen), last, now,
                       dry_run, picked, ci.list_repos, ci.runs_of, ci.open_issue)
    return picked


class RedCiTests(unittest.TestCase):
    red = [_run(2, "failed"), _run(1, "success")]

    def test_a_streak_starts_at_its_first_red_pipeline_after_the_last_green_one(self) -> None:
        runs = [_run(9, "running"), _run(8, "failed"), _run(7, "canceled"), _run(6, "failed"), _run(5, "success"),
                _run(4, "failed")]
        self.assertEqual(triggers.red_streak(runs), {"run_id": 6, "url": runs[3]["web_url"]})
        self.assertIsNone(triggers.red_streak([_run(2, "success"), _run(1, "failed")]))
        self.assertIsNone(triggers.red_streak([_run(2, "canceled"), _run(1, "success")]))
        self.assertIsNone(triggers.red_streak([]))

    def test_the_issue_text_names_only_the_branch_and_the_pipeline_link(self) -> None:
        title, body = triggers.red_issue_text("main", {"run_id": 6, "url": "https://gitlab.example/o/r/-/pipelines/6"})
        self.assertEqual(title, "main is red: pipeline 6")
        self.assertIn("https://gitlab.example/o/r/-/pipelines/6", body)
        self.assertNotIn(":\\", body)

    def test_a_new_red_streak_opens_one_issue_and_queues_one_row(self) -> None:
        ci = _Ci({"app-a": self.red, "app-b": [_run(5, "success")], "app-c": self.red, "app-d": self.red,
                  "app-e": self.red}, fail_repos=("app-e",), unread={"app-f": "HTTP 404"})
        picked = _ci(ci, open_issues=(_issue("app-c", 40, labels=("ci-red-main",)),),
                     taken={"app-d#41": triggers.CI_RUN_KIND})
        self.assertEqual([a["ref"] for a in picked.adds], ["app-a#101"])
        self.assertEqual((picked.adds[0]["trigger"], picked.adds[0]["kind"]), ("ci", triggers.CI_RUN_KIND))
        self.assertEqual(ci.opened, [("app-a", "main")])
        self.assertEqual(list(picked.events), ["ci:app-a:2"])
        skips = dict(picked.skips)
        self.assertEqual(skips["app-c"], "red-main-open trigger=ci")
        self.assertEqual(skips["app-d"], "red-main-open trigger=ci")
        self.assertTrue(skips["app-e"].startswith("ci-unreadable (HTTP 502)"), "an unreadable run list is never green")
        self.assertTrue(skips["app-f"].startswith("ci-unreadable (HTTP 404)"), "an unreadable project is never green")
        self.assertEqual(picked.marks[triggers.MARK_CI], "2026-12-07T12:00:00Z")

    def test_a_project_with_no_default_branch_is_unreadable_not_green(self) -> None:
        picked = _ci(_Ci({"app-a": self.red}, repos={"app-a": ""}))
        self.assertEqual(dict(picked.skips)["app-a"], "ci-unreadable (no default branch) trigger=ci")

    def test_a_removed_row_is_not_re_added_by_the_same_streak(self) -> None:
        ci = _Ci({"app-a": self.red})
        picked = _ci(ci, seen=("ci:app-a:2",))
        self.assertFalse(picked.adds or ci.opened)
        self.assertEqual(dict(picked.skips)["app-a"], "removed-from-plan trigger=ci")

    def test_ci_is_read_at_most_every_fifteen_minutes(self) -> None:
        ci = _Ci({"app-a": self.red})
        picked = _ci(ci, last=NOW - timedelta(minutes=10))
        self.assertEqual(ci.reads, 0)
        self.assertFalse(picked.adds)
        self.assertTrue(any("read-recently" in line for line in picked.lines))
        picked = _ci(ci, last=NOW - timedelta(minutes=16))
        self.assertEqual((ci.reads, len(picked.adds)), (1, 1))

    def test_a_dry_run_opens_no_issue_and_records_nothing(self) -> None:
        ci = _Ci({"app-a": self.red})
        picked = _ci(ci, dry_run=True)
        self.assertFalse(ci.opened or picked.adds or picked.marks)
        self.assertTrue(any(line.startswith("DRAIN_WOULD_OPEN=app-a") for line in picked.lines))

    def test_a_refused_issue_queues_nothing_and_records_no_event(self) -> None:
        picked = _ci(_Ci({"app-a": self.red}, open_fails=True))
        self.assertFalse(picked.adds or picked.events)
        self.assertTrue(dict(picked.skips)["app-a"].startswith("ci-issue-open-failed"))

    def test_an_unreadable_project_list_is_unknown_and_keeps_the_read_time(self) -> None:
        picked = _ci(_Ci(repos=forge.GhError("glab down")))
        self.assertFalse(picked.adds or picked.marks)
        self.assertTrue(any("DRAIN_TRIGGER_CI=unknown reason=repos-unreadable" in line for line in picked.lines))


class LedgerAndPlanTests(unittest.TestCase):
    def test_old_schedule_events_are_pruned_and_label_events_kept(self) -> None:
        old = {"schedule:a#1:2026-10-01T09:30": {"ref": "a#1", "at": "2026-10-01T09:30:00Z"},
               "label:a#2": {"ref": "a#2", "at": "2026-01-01T00:00:00Z"}}
        merged = triggers.merge_events(old, {"label:a#3": {"ref": "a#3", "at": "2026-12-07T12:00:00Z"}}, NOW)
        self.assertEqual(set(merged), {"label:a#2", "label:a#3"})

    def test_a_row_trigger_validates_and_an_unknown_one_is_refused(self) -> None:
        plan = {**chief_plan.empty_plan(), "updated_at": "2026-12-07T12:00:00Z"}
        chief_plan.add_item(plan, "app-a#1", "x", trigger="label")
        self.assertEqual(chief_plan.validate(plan), [])
        plan["queue"][0]["trigger"] = "webhook"
        self.assertTrue(any("trigger" in error for error in chief_plan.validate(plan)))
        with self.assertRaises(ValueError):
            chief_plan.add_item(chief_plan.empty_plan(), "app-a#1", "x", trigger="webhook")

    def test_remember_keeps_refs_events_and_marks(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"COPILOT_HOOKS_STATE_DIR": folder}):
            path = Path(folder) / "ledger.json"
            path.write_text(json.dumps({"version": 1, "refs": {"app-a#9": {"kind": "stale"}}}), encoding="utf-8")
            drain.remember(path, [], {"label:app-a#5": {"ref": "app-a#5", "at": "2026-12-07T12:00:00Z"}},
                           {"ci_read": "x"})
            doc = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(doc["refs"], {"app-a#9": {"kind": "stale"}})
            self.assertIn("label:app-a#5", doc["events"])
            self.assertEqual(doc["marks"], {"ci_read": "x"})
            drain.remember(path, [{"ref": "app-a#10", "kind": "stale"}])
            self.assertIn("label:app-a#5", json.loads(path.read_text(encoding="utf-8"))["events"])

    def test_a_ledger_with_a_non_mapping_events_entry_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            path.write_text(json.dumps({"version": 1, "refs": {}, "events": []}), encoding="utf-8")
            with self.assertRaises(ValueError):
                drain.load_ledger_doc(path)

    def test_a_trigger_row_gets_its_own_brief_and_an_audit_row_keeps_the_audit_one(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"COPILOT_HOOKS_STATE_DIR": folder}):
            audit = drain.write_brief("app-a#1", "perf-review").read_text(encoding="utf-8")
            issue = drain.write_brief("app-a#2", triggers.ISSUE_KIND).read_text(encoding="utf-8")
            red = drain.write_brief("app-a#3", triggers.CI_RUN_KIND).read_text(encoding="utf-8")
        self.assertIn("audit-managed findings issue (perf-review)", audit)
        self.assertIn("queued by the chief's issue trigger", issue)
        self.assertIn("a red-CI issue (ci-run)", red)
        for text in (issue, red):
            self.assertNotIn("audit-managed findings", text)
            self.assertIn("Standing rules for this run", text)
            self.assertNotIn("__", text)


COLUMNS = {"claude_turn": [{"alive": True, "session_id": "lane", "project": "app-a"}], "your_turn": []}


class DrainEndToEndTests(unittest.TestCase):
    """cmd_drain with a live lane on app-a, so a pass only queues: the row lands in the plan once."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.plan = self.dir / "plan.json"
        self.ledger = self.dir / drain.LEDGER_FILENAME
        self.settings: dict = _on(trigger_label=True)
        env = {"COPILOT_HOOKS_STATE_DIR": str(self.dir)}
        for patcher in (
            mock.patch.dict(os.environ, env),
            mock.patch.object(launcher, "_request", self._request),
            mock.patch.object(launcher, "fetch_issue_state", lambda *a, **k: {"state": "OPEN", "labels": []}),
            mock.patch.object(triggers, "signed_in_user", lambda: OWNER),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("APP_LAUNCHER_SESSION_ID", None)
        self.issues = [_issue("app-a", 1, labels=("chief-queue",)),
                       _issue("app-a", 2, labels=("chief-queue",), author="stranger")]

    def _request(self, base_url: str, path: str, **kwargs: object) -> dict:
        if path == "/api/board/chief/settings":
            return {"settings": {"worker_cap": 3, "worker_cap_scope": "all", **self.settings}}
        if path == "/api/board":
            return {"columns": COLUMNS, "live_sessions": {"available": True}, "stale": False}
        raise AssertionError(f"unexpected path: {path}")

    def _drain(self, dry_run: bool = False) -> tuple:
        args = argparse.Namespace(dry_run=dry_run, plan_file=str(self.plan), base_url=launcher.DEFAULT_BASE_URL)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = drain.cmd_drain(args, fetch=lambda: (list(self.issues), []))
        return code, out.getvalue()

    def _queue(self) -> list:
        return json.loads(self.plan.read_text(encoding="utf-8"))["queue"]

    def test_a_switch_off_queues_nothing(self) -> None:
        self.settings = _on(trigger_label=False)
        code, out = self._drain()
        self.assertEqual(code, 0)
        self.assertFalse(self.plan.exists())
        self.assertNotIn("DRAIN_ADDED", out)

    def test_a_dry_run_previews_the_row_and_writes_nothing(self) -> None:
        _code, out = self._drain(dry_run=True)
        self.assertIn("DRAIN_WOULD_ADD=app-a#1 kind=issue model=default trigger=label", out)
        self.assertFalse(self.plan.exists() or self.ledger.exists())

    def test_one_row_lands_once_and_stays_removed(self) -> None:
        _code, out = self._drain()
        self.assertEqual([(r["repo"], r["ref"], r.get("trigger"), r.get("model")) for r in self._queue()],
                         [("app-a", "#1", "label", None)])
        self.assertIn("DRAIN_SKIPPED=app-a#2 reason=not-owner-authored trigger=label", out)
        doc = json.loads(self.ledger.read_text(encoding="utf-8"))
        self.assertIn("label:app-a#1", doc["events"])
        self.assertEqual(doc["refs"]["app-a#1"]["kind"], triggers.ISSUE_KIND)
        self._drain()
        self.assertEqual(len(self._queue()), 1, "a second pass adds no second row")
        chief_plan.update(self.plan, lambda d: d["queue"].clear())
        _code, out = self._drain()
        self.assertEqual(self._queue(), [])
        self.assertIn("DRAIN_SKIPPED=app-a#1 reason=removed-from-plan", out)


if __name__ == "__main__":
    unittest.main()
