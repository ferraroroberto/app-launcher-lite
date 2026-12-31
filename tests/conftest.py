"""Shared pytest fixtures for app-launcher-lite.

Mirrors the pattern used by sister projects (repo-b / repo-a):
build a fresh FastAPI ``create_app()`` against an isolated temp config dir,
with the expensive deps (session-host loopback client, audit log writer)
swapped for mocks. Tests run in-process via ``TestClient`` — no live tray,
no real session-host on :8466, no disk writes outside ``tmp_path``.

The live-tray Playwright suite lives separately under ``tests/e2e/`` and is
opt-in via ``pytest -m smoke``.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Dict, Iterator
from unittest.mock import MagicMock

import pytest
from anyio.from_thread import start_blocking_portal

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Redirect this repo's whole fleet runtime-data directory before any app
# module is imported, so `src.jobs.history.index.INDEX_DIR` — resolved at import time —
# never points at the real store during a test run.
#
# The per-test `_isolated_jobs_index` fixture below is the precise isolation;
# this is the backstop it needs. `jobs_index.ensure_index()` is dispatched to
# a pool thread, and a thread can land its write *after* monkeypatch has
# restored `INDEX_DIR`, so a purely function-scoped patch leaks the real
# production index intermittently — observed on roughly one full run in two.
# Setting the env var makes the module-level default itself safe, so a late
# thread has nowhere unsafe to write, and spawned servers inherit it. Assigned,
# not defaulted: an outer value is where the real data was moved to.
from tests.e2e._autoboot_env import runtime_data_env  # noqa: E402

os.environ.update(runtime_data_env(Path(tempfile.gettempdir()) / "app-launcher-lite-test-runtime-data"))

# Same reason, for the audit module's session files (issue #913).
# `src.audit` resolves its directory from `__file__`, so the real-PTY tests
# that drive a genuine ConPTY through `PtySession` — the submit probes and the
# #64 readback — wrote their `<id>.transcript` into the checkout's own
# `webapp/sessions`, the directory the phone reads. Small next to what the e2e
# gate used to add there (5 files per run against a measured 228), but the
# same defect, and it is the half a browser-suite fix can't reach: these
# sessions live inside the pytest process, so the isolation has to be in place
# before `src.audit` is imported. `setdefault`, so a deliberate outer override
# still wins — and so the e2e autoboot's own per-run override still applies to
# the processes it spawns.
os.environ.setdefault(
    "LAUNCHER_AUDIT_DIR",
    str(Path(tempfile.gettempdir()) / "app-launcher-test-sessions"),
)

# And the logs: `create_app()` and the Job executor attach file handlers to
# process-wide loggers, so every later test's fake events would land in the
# checkout's live `webapp/*.log`. Resolved at import, hence set here; the
# servers the e2e autoboot spawns inherit it. Assigned, not defaulted.
os.environ["LAUNCHER_LOG_DIR"] = str(Path(tempfile.gettempdir()) / "app-launcher-lite-test-logs")

# The login password hash (`src/password.py`) is read on every login, so a run
# must never see the live `config/app_password.json`: point it at a file that
# does not exist. Assigned, not defaulted, so no outer value can reach the live
# file; the e2e autoboot's spawned servers inherit it.
os.environ["APP_PASSWORD_FILE"] = str(Path(tempfile.mkdtemp(prefix="app-launcher-password-")) / "app_password.json")

# An outer LAUNCHER_WEBAPP_CONFIG outranks the temp config the fixtures write,
# which sends every path that file leaves out back to the live default. Removed,
# so no outer value reaches a test.
os.environ.pop("LAUNCHER_WEBAPP_CONFIG", None)

# No test may reach whatever hub happens to run on this machine, for the run and
# the servers it spawns: detection is off, and the variable that outranks
# `~/.fleet/endpoints.toml` holds a non-address, which the resolver reads as
# `unknown` without going further. A lookup test clears both.
os.environ["FLEET_HUB_DETECT"] = "off"
os.environ["FLEET_LOCAL_LLM_HUB_LITE_URL"] = "off"

# And no test may write the live chief mailbox or plan, whatever led it there.
from tests import _live_state_guard  # noqa: E402
from tests._auth import AUTH_HEADER, FIXTURE_AUTH_TOKEN  # noqa: E402

_live_state_guard.install()

# Credential hygiene (issue #907): every test report — browser suite included —
# is scrubbed of credentials before any reporter writes it. Re-exported so
# pytest registers the hook from this conftest; imported only after the
# runtime-data redirect above, since it pulls in `src.webapp_config`.
# Gate progress log (issues #534, #943): per-test START/DONE lines, a bounded
# traceback excerpt under each FAILED line, and a slowest-tests summary, written
# to LAUNCHER_VERIFY_PROGRESS_LOG when the pre-ship gate sets it. Re-exported so
# pytest registers the hooks from this conftest; the summary is written from
# `pytest_sessionfinish` below.
from src.jobs.schedule import schtasks as jobs_schtasks  # noqa: E402
from tests import _progress_log  # noqa: E402
from tests._credential_hygiene import pytest_runtest_makereport  # noqa: E402,F401
from tests._progress_log import (  # noqa: E402,F401
    pytest_runtest_logreport,
    pytest_runtest_logstart,
)

# Tests read host identity (account name, home folder) only through this fixture (host-identity rule).
from tests.host._synthetic_host import synthetic_host  # noqa: E402,F401

# Directory listings come back shuffled while a test body runs (opt-in in
# .fleet.toml [listing_shuffle]), so a sorted-order assumption fails here and
# not on the Mac.
pytest_plugins = ["tests.listing_shuffle._listing_shuffle"]

# --- tests/ source-mutation guard (#822) -------------------------------------
#
# A test that silently rewrites a tracked source file and still reports green is
# worse than a failing test. `_pty_readback_child.py` did exactly that: a spawn
# argument was mangled, the child truncated its own source, 3 tests quietly
# stopped existing, and the run was green. Nothing noticed until an unrelated
# `git diff` showed `43 ---------`.
#
# So: fingerprint every `.py` under tests/ at session start and re-check at
# finish. This is a whole-directory invariant rather than a fix for that one
# helper, because the class of bug — a test process writing to a path it
# resolved wrongly — is not specific to it.
_TESTS_DIR = Path(__file__).resolve().parent
_SKIP_DIRS = {"__pycache__", ".pytest_cache", "node_modules"}
_source_fingerprints: dict[Path, int] = {}


def _iter_test_sources() -> Iterator[Path]:
    for path in _TESTS_DIR.rglob("*.py"):
        if any(part in _SKIP_DIRS for part in path.relative_to(_TESTS_DIR).parts):
            continue
        yield path


def _fingerprint_test_sources() -> dict[Path, int]:
    """Map each test source to a cheap content fingerprint (CRC32 of its bytes).

    CRC32 rather than a cryptographic hash: this is corruption detection, not
    tamper detection, and it keeps the whole sweep well under a tenth of a
    second for ~200 files.
    """
    import zlib

    prints: dict[Path, int] = {}
    for path in _iter_test_sources():
        try:
            prints[path] = zlib.crc32(path.read_bytes())
        except OSError:
            continue
    return prints


def pytest_sessionstart(session) -> None:
    _source_fingerprints.update(_fingerprint_test_sources())


def _check_test_sources_unmodified(session) -> None:
    """Fail the run if it mutated or deleted a test source it did not create."""
    if not _source_fingerprints:
        return
    after = _fingerprint_test_sources()
    changed = sorted(
        str(p.relative_to(_TESTS_DIR))
        for p, before in _source_fingerprints.items()
        if after.get(p) != before
    )
    strays = sorted(
        str(p.relative_to(_TESTS_DIR))
        for p in _TESTS_DIR.rglob("*.ready")
        if not any(part in _SKIP_DIRS for part in p.relative_to(_TESTS_DIR).parts)
    )
    if not changed and not strays:
        return
    lines = ["the tests/ tree changed while this run was in flight:"]
    for name in changed:
        lines.append(f"  modified/deleted: {name}")
    for name in strays:
        lines.append(f"  stray artifact:   {name}")
    # Two causes produce this, and the guard cannot tell them apart: a test that
    # wrote to a path it resolved wrongly (the #822 bug), or someone editing a
    # test file while the suite ran. Say both rather than accuse the suite —
    # a guard that misattributes its own trigger trains people to ignore it.
    lines.append("")
    lines.append("Either a test wrote to a path it resolved wrongly, or a file was")
    lines.append("edited mid-run. If you were not editing, treat it as the former:")
    lines.append("  git status tests/   then   git checkout -- tests/")
    message = "\n".join(lines)
    # Print as well as fail: a non-zero exit status alone is easy to misread as
    # an ordinary test failure, and the actionable part is *which* file moved.
    print(f"\n❌ {message}", file=sys.stderr)
    session.exitstatus = 1


def pytest_sessionfinish(session, exitstatus) -> None:
    _check_test_sources_unmodified(session)
    _progress_log.write_session_summary(exitstatus)


@pytest.fixture
def project_root() -> Path:
    return PROJECT_ROOT


@pytest.fixture(autouse=True)
def _no_real_restart(monkeypatch):
    """Never start a real restart from a test: the tray recipe, or the
    session-host's, which ends every live terminal session. Patched on the
    vendored module, which the app's restart router looks up per call; a test
    that reaches the spawn replaces this with its own recorder."""
    from src import self_restart

    def _refuse(spec_path, root):
        raise AssertionError(f"a test tried to start a real restart: {spec_path}")

    monkeypatch.setattr(self_restart, "spawn_detached", _refuse)


@pytest.fixture(autouse=True)
def _no_real_task_start(monkeypatch):
    """Never start a real Task Scheduler entry from a test: it would run a live Job."""
    from src.jobs.schedule import schtasks

    def _refuse(name, runner=None):
        raise AssertionError(f"a test tried to start a real scheduled task: {name}")

    monkeypatch.setattr(schtasks, "start_task", _refuse)


@pytest.fixture(autouse=True)
def _no_real_mirror_window(request, monkeypatch):
    """Never spawn a real PC mirror window from a non-e2e test (issue #279).

    The launch handlers — the Apps tab (``routers/apps.py``) and the Team OS
    tab (``routers/team_os.py``) — call ``open_local_terminal_window`` when
    ``should_mirror_to_pc`` is True, which it is under ``TestClient`` (its
    request host isn't loopback). Left real, each launch spawns an Edge
    ``--app`` window the unit test never tears down, littering the desktop with
    ``app-launcher-lite-mirror-*`` windows. Stub the name as imported into each
    router so any launch test — present or future — is leak-proof from one
    place.

    The ``launcher`` module's own function is intentionally left intact so
    ``tests/unit/launching/test_launcher_mirror_hwnd.py`` can still exercise it directly with
    the inner spawn stubbed. Skipped for the live-tray e2e (``smoke``) suite,
    which drives a separate webapp process this in-process patch can't reach.
    """
    if request.node.get_closest_marker("smoke"):
        return
    for mod_name in (
        "app.webapp.routers.machine.apps",
        "app.webapp.routers.settings.team_os",
        "app.webapp.routers.board.board",
        "app.webapp.routers.board.board_chief",
    ):
        module = importlib.import_module(mod_name)
        if hasattr(module, "open_local_terminal_window"):
            monkeypatch.setattr(
                module, "open_local_terminal_window", lambda *a, **k: None
            )


@pytest.fixture(autouse=True)
def _no_machine_config_json(request, tmp_path_factory, monkeypatch):
    """Resolve the ports from the code defaults, never from this machine's ``config.json``.

    ``webapp.port`` and ``webapp.session_host_port`` come from that file, so a
    PC whose Lite install sits on other ports would otherwise change what a
    unit test sees. A test that exercises the file points
    ``app_config.DEFAULT_CONFIG_PATH`` at its own copy. Skipped for the e2e
    suite, whose processes read the real file.
    """
    if request.node.get_closest_marker("smoke"):
        return
    from src import app_config

    absent = tmp_path_factory.getbasetemp() / "no-machine-config" / "config.json"
    monkeypatch.setattr(app_config, "DEFAULT_CONFIG_PATH", absent)


def _no_schtasks(argv, **_kwargs):
    raise FileNotFoundError("tests never run the real schtasks")


# Installed at import, not per test: a jobs tick on a thread that outlives its
# test must find the fake too. Every call reads as "no Task Scheduler on this
# host". A test that needs a real process sets `_popen` back itself.
jobs_schtasks._popen = _no_schtasks


@pytest.fixture(autouse=True)
def fake_injector(monkeypatch):
    """Never inject real mouse or keyboard input from a test (#1521).

    Every Screen-control event goes out through ``desktop_input.get_injector``;
    here it is a recorder for the whole suite, so no test can move the
    owner's mouse or type into their desktop. A test that asserts on what
    would have been sent asks for this fixture by name. The e2e suite's
    disposable webapp gets the same through ``LAUNCHER_SCREEN_FAKE_INPUT=1``.
    """
    from src.desktop import input as desktop_input

    recorder = desktop_input.RecordingInjector()
    monkeypatch.setattr(desktop_input, "get_injector", lambda: recorder)
    monkeypatch.setattr(desktop_input, "_injector", recorder)
    return recorder


@pytest.fixture(autouse=True)
def fake_clipboard(monkeypatch):
    """Never touch the real Windows clipboard from a test (#1719).

    The Screen view's ``clipboard_set`` goes out through
    ``desktop_clipboard.get_clipboard``; here it is a recorder for the whole
    suite, so no test can overwrite what the owner just copied. A test that
    asserts on what would have been copied asks for this fixture by name. The
    e2e suite's disposable webapp gets the same through
    ``LAUNCHER_SCREEN_FAKE_INPUT=1``.
    """
    from src.desktop import clipboard as desktop_clipboard

    recorder = desktop_clipboard.RecordingClipboard()
    monkeypatch.setattr(desktop_clipboard, "get_clipboard", lambda: recorder)
    monkeypatch.setattr(desktop_clipboard, "_clipboard", recorder)
    return recorder


@pytest.fixture(autouse=True)
def _isolated_spawned_apps(tmp_path, monkeypatch):
    """Give each test its own launched-app records file and an empty tracker.

    ``src.app_runtime`` re-adopts whatever the file names on first use; a
    record left by another test (or another run) whose fake pid happens to be
    a live process would otherwise show up as a phantom running app.
    """
    from src import app_runtime

    monkeypatch.setattr(app_runtime, "STATE_FILE", tmp_path / "spawned-apps.json")
    monkeypatch.setattr(app_runtime, "_instances", {})
    monkeypatch.setattr(app_runtime, "_loaded", False)


@pytest.fixture
def isolated_jobs(tmp_path, monkeypatch):
    """Run history, the run queue and ``jobs.json`` all under ``tmp_path``.

    ``JOBS_RUNS_DIR`` / ``JOBS_QUEUE_PATH`` are owned by ``src.jobs.history.history`` /
    ``src.jobs.run.queue``, so they are patched there, not on the ``src.jobs`` facade.
    """
    from src.jobs.history import history as jobs_history_mod
    from src.jobs.registry import config as jc
    from src.jobs.run import queue as jobs_queue_mod

    monkeypatch.setattr(jobs_history_mod, "JOBS_RUNS_DIR", tmp_path)
    monkeypatch.setattr(jobs_queue_mod, "JOBS_QUEUE_PATH", tmp_path / "_queue.json")
    monkeypatch.setattr(jc, "DEFAULT_JOBS_PATH", tmp_path / "jobs.json")
    return tmp_path


@pytest.fixture(autouse=True)
def _isolated_jobs_index(tmp_path, monkeypatch):
    """Give each test its own Jobs index.

    The index used to live inside the run-history root, so patching
    ``jobs_history.JOBS_RUNS_DIR`` gave every test a private index for free —
    which ~20 tests and the opt-in ``webapp_client`` fixture relied on. Since
    project-scaffolding#243 the index no longer follows ``JOBS_RUNS_DIR``, so
    without this they would all share one index for the whole session and see
    each other's runs.

    Staying off the *real* index is the module-level ``runtime_data_env``
    above, not this fixture — verified by disabling this fixture and confirming
    a jobs test still writes only into the temp root.
    """
    from src.jobs.history import index as jobs_index_mod

    monkeypatch.setattr(jobs_index_mod, "INDEX_DIR", tmp_path / "jobs_index")


@pytest.fixture(autouse=True)
def _fresh_jobs_snapshot(monkeypatch):
    """Every test starts with an empty jobs runtime snapshot (#1324), and by
    default every read rebuilds it, so a test that writes a run and then GETs
    ``/api/jobs`` sees it as it did before the snapshot existed. The
    background tick never builds under test: a build left running on one
    test's temp dirs must not land in the next test's snapshot. The
    snapshot's own tests (``test_jobs_snapshot.py``) put the real ages back.
    """
    from src.jobs.history import snapshot as jobs_snapshot

    jobs_snapshot.reset()
    monkeypatch.setattr(jobs_snapshot, "MAX_AGE_SECONDS", -1.0)
    monkeypatch.setattr(jobs_snapshot, "DEMAND_WINDOW_SECONDS", -1.0)
    yield
    jobs_snapshot.reset()


@pytest.fixture(autouse=True)
def _isolated_jobs_registry(request, tmp_path, monkeypatch):
    """Never let a test's run-record read consult the real ``jobs.json``.

    Since #1316 every ``jobs_history.read_run`` looks up the owning job's
    ``exit_outcomes`` in the registry, so a test that only redirects
    ``JOBS_RUNS_DIR`` would otherwise classify its runs against whatever the
    dev box's ``config/jobs.json`` declares. Tests that write a registry of
    their own re-patch ``DEFAULT_JOBS_PATH`` on top of this. Skipped for the
    ``smoke`` suite, which drives a separate webapp process.
    """
    if request.node.get_closest_marker("smoke"):
        return
    from src.jobs.history import dismissed as jobs_dismissed_mod
    from src.jobs.registry import config as jobs_cfg_mod

    monkeypatch.setattr(
        jobs_cfg_mod, "DEFAULT_JOBS_PATH", tmp_path / "isolated-jobs.json"
    )
    # Nor the dismissed-alert marks (#1669): the Board's job cards read them.
    monkeypatch.setattr(
        jobs_dismissed_mod, "JOBS_DISMISSED_FILE", tmp_path / "isolated-jobs-dismissed.json"
    )


@pytest.fixture(autouse=True)
def copilot_remote_calls(tmp_path, monkeypatch):
    """Never let a test write or read the real Copilot user settings.

    A Copilot launch applies the Remote session switch through
    ``copilot config``, which edits ``~/.copilot/settings.json``; the Settings
    payload reads that file. Both are redirected to a temp file, and each
    ``apply`` call is recorded (its ``enabled`` argument) for the test that
    asserts what a launch asked for.
    """
    from src.launching import copilot_remote

    calls: list = []
    monkeypatch.setattr(copilot_remote, "settings_path", lambda: tmp_path / "copilot-settings.json")
    monkeypatch.setattr(
        copilot_remote, "apply", lambda enabled, **_kw: calls.append(enabled) or "applied"
    )
    return calls


@pytest.fixture(autouse=True)
def copilot_subagent_syncs(monkeypatch):
    """Never let a test rewrite the real Copilot settings' sub-agent models.

    A Settings save of the sub-agent model writes ``~/.copilot/settings.json``;
    each ``sync`` call is recorded (its model) instead. The module's own tests
    keep a reference to the real function and point it at a temp home.
    """
    from src.launching import copilot_subagents

    calls: list = []

    def fake_sync(model, repo_roots, **_kw):
        calls.append(model)
        return copilot_subagents.SyncResult(state="unchanged", model=model, agents=0, builtins="found")

    monkeypatch.setattr(copilot_subagents, "sync", fake_sync)
    return calls


@pytest.fixture(autouse=True)
def _isolated_cleared_alerts(monkeypatch, tmp_path):
    """The cleared PC load alerts are a file the webapp writes."""
    from src.monitoring import pc_alerts
    monkeypatch.setattr(pc_alerts, "CLEARED_FILE", tmp_path / "pc-load-cleared.json")


@pytest.fixture(autouse=True)
def _isolated_team_os_titles(tmp_path, monkeypatch):
    """The names given to Team OS conversations never reach the real store."""
    from src.team_os import titles as team_os_titles_mod
    monkeypatch.setattr(team_os_titles_mod, "STORE_FILE", tmp_path / "team-os-titles.json")


@pytest.fixture(autouse=True)
def _isolated_chief_pointer(request, tmp_path, monkeypatch):
    """Never read or write the real chief pointer from a test (issue #675).

    ``src.chief.pointer`` resolves ``webapp/chief-pointer.json`` off the repo
    root, and the chief resume lookup consults it on every call — so without
    this, a pointer sitting on the dev box would silently steer
    ``_find_resumable_chief_session_id`` tests, and a test that exercised the
    write path would clobber the real standing chief's pointer. Autouse rather
    than opt-in for exactly that reason: the risk is to tests that never
    mention the pointer at all. Skipped for the ``smoke`` suite, which drives a
    separate webapp process this in-process patch can't reach.
    """
    if request.node.get_closest_marker("smoke"):
        return
    from app.webapp.routers.board import board_chief as chief_router
    from src.chief import pointer as chief_pointer_mod
    from src.chief.planning import answers as chief_answers_mod
    monkeypatch.setattr(
        chief_pointer_mod, "CHIEF_POINTER_FILE", tmp_path / "chief-pointer.json"
    )
    # Same for the answer sheet's answered marks (#1487).
    monkeypatch.setattr(
        chief_answers_mod, "CHIEF_ANSWERED_FILE", tmp_path / "chief-answered.json"
    )
    # The journal card's last-look and the morning digest's read stamps are files the webapp writes.
    # Web push never reads the live key pair or devices, and never sends.
    from src import web_push as web_push_mod
    monkeypatch.setattr(web_push_mod, "CONFIG_FILE", tmp_path / "web_push.json")
    monkeypatch.setattr(web_push_mod, "STATE_FILE", tmp_path / "web-push-state.json")

    def _no_real_push(*_args, **_kwargs):
        raise RuntimeError("tests never send a real web push")

    monkeypatch.setattr(web_push_mod, "_post", _no_real_push)
    from src.board import morning_digest as morning_digest_mod
    from src.chief.planning import journal as chief_journal_mod
    monkeypatch.setattr(morning_digest_mod, "READ_FILE", tmp_path / "board-digest-read.json")
    monkeypatch.setattr(
        chief_journal_mod, "CHIEF_JOURNAL_LOOK_FILE", tmp_path / "chief-journal-look.json"
    )
    # And the Board's owner-check marks, whose cache is module memory too.
    from src.board.owner import owner_checks as owner_checks_mod
    monkeypatch.setattr(
        owner_checks_mod, "MARKS_FILE", tmp_path / "owner-check-marks.json"
    )
    owner_checks_mod.reset_owner_cache()
    # The answer sheet's sent answers are a file the webapp writes.
    from src.board.cards import answer_jobs as answer_jobs_mod
    monkeypatch.setattr(
        answer_jobs_mod, "ANSWER_JOBS_FILE", tmp_path / "board-answer-jobs.json"
    )
    monkeypatch.setattr("src.board.cards.lane_steer.LANE_PAUSES_FILE", tmp_path / "isolated-lane-pauses.json")
    # The proof judge's verdicts go to tmp, and no test starts a real judge.
    from src.board.proof import proof_judge as proof_judge_mod
    from src.board.proof import proof_verdicts as proof_verdicts_mod
    monkeypatch.setattr(proof_verdicts_mod, "STORE_FILE", tmp_path / "proof-verdicts.json")
    # The Team OS tab's last-launched stamps are a file every skill launch writes.
    from src.team_os import ledger as team_os_ledger_mod
    monkeypatch.setattr(team_os_ledger_mod, "STORE_FILE", tmp_path / "team-os-last-launched.json")
    from src.team_os import last_session as team_os_last_session_mod
    monkeypatch.setattr(team_os_last_session_mod, "STORE_FILE", tmp_path / "team-os-last-session.json")
    monkeypatch.setattr(proof_judge_mod, "_worker", proof_judge_mod._Worker(spawn=lambda target: None))
    # The lid keep-awake switch: its saved values go to tmp, and powercfg is
    # a plan with no lid, so no test reads or changes a real power plan.
    import subprocess as _subprocess

    from src.desktop import lid_keep_awake as lid_keep_awake_mod
    monkeypatch.setattr(lid_keep_awake_mod, "STATE_FILE", tmp_path / "lid-keep-awake.json")
    monkeypatch.setattr(
        lid_keep_awake_mod, "_run_powercfg",
        lambda args: _subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
    )

    # A forge refresh starts the owner-check list; in a test it must never
    # reach the real CLI (and GitHub). Tests that read it fake _run_cli.
    def _no_real_cli(*_args, **_kwargs):
        raise owner_checks_mod.OwnerCheckError("tests never run the real owner_check CLI")

    monkeypatch.setattr(owner_checks_mod, "_run_cli", _no_real_cli)

    # Nor may a refresh read an issue body from GitHub for an old check's Try.
    def _no_real_body(*_args, **_kwargs):
        raise owner_checks_mod.forge.GlabError("tests never read a real issue body")

    monkeypatch.setattr(owner_checks_mod, "_fetch_body", _no_real_body)

    # The write-side memo is module-level and would otherwise leak one test's
    # chief into the next (a second test would then observe "no write").
    monkeypatch.setattr(chief_router, "_last_noted_chief_conversation", "")


@pytest.fixture(autouse=True)
def _isolated_gitlab_sign_in(tmp_path, monkeypatch):
    """No test reads this machine's ``.env`` or its saved token location."""
    from src.clients import glab_cli, glab_signin

    monkeypatch.setattr(glab_signin, "ENV_FILE", tmp_path / "absent.env")
    monkeypatch.setattr(glab_signin, "settings", lambda: ("", ""))
    glab_cli.forget_sign_in_probe()


@pytest.fixture
def sample_webapp_config() -> dict:
    """Parse the committed sample once per test."""
    return json.loads(
        (PROJECT_ROOT / "config" / "webapp_config.sample.json").read_text(
            encoding="utf-8"
        )
    )


def _isolate_webapp_files(tmp_path: Path, monkeypatch) -> Dict[str, Path]:
    """Point every on-disk file the webapp reads at ``tmp_path``; the paths by role."""
    # The two on-disk configs the app reads on startup. Point both at temp
    # paths so a stray real config can never affect the test.
    tmp_apps_root = tmp_path / "scan_root"
    tmp_apps_root.mkdir()
    tmp_projects_dir = tmp_path / "projects_dir"
    tmp_projects_dir.mkdir()

    # webapp_config.json — empty file with valid defaults overlaid.
    tmp_webapp_cfg = tmp_path / "webapp_config.json"
    tmp_webapp_cfg.write_text(
        json.dumps(
            {
                "host": "127.0.0.1",
                "port": 8465,
                "projects_dir": str(tmp_projects_dir),
                "apps_scan_root": str(tmp_apps_root),
                "claude_model": "opus",
                "claude_model_efforts": {},
                "claude_verbose": True,
                "claude_debug": False,
                "auth_token": FIXTURE_AUTH_TOKEN,
                "auth_password": "",
                "session_host_port": 8466,
                # Board tab (issue #300): point the sessions-state file at a
                # temp path so a test can never read the real hook-written
                # ~/.claude/hooks/state/sessions-state.json.
                "sessions_state_file": str(tmp_path / "sessions-state.json"),
                # Same reasoning for the rate-limits cache (issue #326): never
                # let a test touch ~/.claude/hooks/state/rate-limits.json.
                "rate_limits_file": str(tmp_path / "rate-limits.json"),
                # ...and for the chief's plan (#1279).
                "chief_plan_file": str(tmp_path / "chief-plan.json"),
                # The chief mailbox: a cap raise writes an event here, so a
                # test must never reach ~/.claude/hooks/state/chief-inbox.
                "chief_inbox_dir": str(tmp_path / "chief-inbox"),
            }
        ),
        encoding="utf-8",
    )
    from src import webapp_config as webapp_cfg_mod
    monkeypatch.setattr(webapp_cfg_mod, "DEFAULT_CONFIG_PATH", tmp_webapp_cfg)

    # apps.json — start empty so registry tests own their fixtures.
    tmp_registry = tmp_path / "apps.json"
    from src import registry as registry_mod
    monkeypatch.setattr(registry_mod, "DEFAULT_REGISTRY_PATH", tmp_registry)

    # jobs.json + webapp/jobs/ — same isolation as apps.json. Both
    # belong to the Jobs tab (issue #47); the API router reads
    # DEFAULT_JOBS_PATH and writes run records under JOBS_RUNS_DIR.
    tmp_jobs_cfg = tmp_path / "jobs.json"
    tmp_jobs_runs = tmp_path / "jobs_runs"
    from src.jobs.history import history as jobs_history_mod
    from src.jobs.registry import config as jobs_cfg_mod
    monkeypatch.setattr(jobs_cfg_mod, "DEFAULT_JOBS_PATH", tmp_jobs_cfg)
    # JOBS_RUNS_DIR is owned by src.jobs.history.history (issue #315 split) — patch
    # it there, not on the src.jobs facade, so runs_dir()/list_runs()/etc.
    # (which read their own module's global, not the facade's copy) see it.
    monkeypatch.setattr(jobs_history_mod, "JOBS_RUNS_DIR", tmp_jobs_runs)

    # app_config.json — also redirect to tmp so create_app's load_app_config
    # doesn't read the real one. The launcher's app_config has very little
    # surface, so an empty file is fine; load_app_config defaults the rest.
    tmp_app_cfg = tmp_path / "config.json"
    tmp_app_cfg.write_text("{}", encoding="utf-8")
    from src import app_config as app_cfg_mod
    if hasattr(app_cfg_mod, "DEFAULT_CONFIG_PATH"):
        monkeypatch.setattr(app_cfg_mod, "DEFAULT_CONFIG_PATH", tmp_app_cfg)

    # The TLS pair decides the URL a PC window opens, so the host's own
    # certificate stays out of every test: they all see a cert-less computer.
    from app.webapp.routers import _helpers
    monkeypatch.setattr(_helpers, "PROJECT_ROOT", tmp_path)

    return {
        "registry": tmp_registry,
        "apps_scan_root": tmp_apps_root,
        "projects_dir": tmp_projects_dir,
        "webapp_cfg": tmp_webapp_cfg,
        "jobs_cfg": tmp_jobs_cfg,
        "jobs_runs": tmp_jobs_runs,
    }


def _mock_session_client(monkeypatch, routers: list) -> MagicMock:
    """One session-host client mock on every router holding its own reference."""
    from src.clients import session as real_session_client
    session_mock = MagicMock()
    session_mock.list_sessions.return_value = []
    session_mock.stop.return_value = {"ok": True}
    session_mock.create_session.return_value = {
        "session_id": "test-session-1",
        "kind": "pty",
    }
    session_mock.upload_image.return_value = {"path": "stub.png"}
    # Default: no session-host in the test env (#615) — /api/version's
    # freshness check degrades to "unreachable", never a real loopback call.
    session_mock.identity.return_value = None
    session_mock.SessionHostError = real_session_client.SessionHostError
    for router in routers:
        monkeypatch.setattr(router, "session_client", session_mock)
    return session_mock


def _stub_audit(monkeypatch, routers: list) -> MagicMock:
    """One audit mock on every router that writes audit lines, so no file
    lands in webapp/sessions/ during tests."""
    audit_mock = MagicMock()
    for router in routers:
        monkeypatch.setattr(router, "audit", audit_mock)
    return audit_mock


@pytest.fixture(scope="session")
def _client_loop() -> Iterator[tuple]:
    """The one event loop every ``webapp_client`` request in this process runs
    on, as ``(portal, its own tasks)``. A TestClient left alone opens a loop per
    request, and on Windows each loop costs a loopback socket pair that then
    holds a port in TIME_WAIT."""
    with start_blocking_portal() as portal:
        yield portal, portal.call(asyncio.all_tasks)


async def _cancel_leftover_tasks(keep: set) -> None:
    """End what a test's requests left running, as closing a loop would."""
    leftovers = asyncio.all_tasks() - keep - {asyncio.current_task()}
    for task in leftovers:
        task.cancel()
    await asyncio.gather(*leftovers, return_exceptions=True)


@pytest.fixture
def _client_portal(_client_loop) -> Iterator:
    """The shared loop for one test, cleared of its leftover tasks afterwards."""
    portal, loop_tasks = _client_loop
    yield portal
    portal.call(_cancel_leftover_tasks, loop_tasks)


@pytest.fixture
def webapp_client(tmp_path: Path, monkeypatch, _client_portal) -> Iterator[tuple]:
    """Build a fresh launcher webapp wired to temp dirs + mocked deps.

    Yields ``(client, app, overrides)``:
      - ``client`` — fastapi.testclient.TestClient
      - ``app`` — the FastAPI instance (so tests can mutate ``app.state``)
      - ``overrides`` — dict of the mocks, so tests can configure return
        values / assert call args.

    The client sends ``FIXTURE_AUTH_TOKEN``, the configured ``auth_token``;
    ``auth_password`` is empty. An auth test sets its own ``auth_token`` (the
    default header then no longer matches) or sends its own header.
    """
    paths = _isolate_webapp_files(tmp_path, monkeypatch)

    # A launch route refuses an agent CLI that is not on PATH. Whether the
    # machine running the suite has Copilot installed must not decide the
    # result, so the probe answers "installed" unless a test pins otherwise.
    from src import agents as agents_mod
    monkeypatch.setattr(agents_mod, "is_installed", lambda _agent_id: True)

    # Now import the server + routers. Important: import after monkeypatching
    # the config paths, but before patching session_client / audit (which are
    # module-level references inside each router that talks to them).
    from app.webapp import server as server_mod
    from app.webapp.routers import misc as misc_router
    from app.webapp.routers.board import board as board_router
    from app.webapp.routers.board import board_chief as board_chief_router
    from app.webapp.routers.board import board_lane as board_lane_router
    from app.webapp.routers.board import board_spawn as board_spawn_router
    from app.webapp.routers.machine import apps as apps_router
    from app.webapp.routers.sessions import session_restart as session_restart_router

    # Mock the session-host loopback client. Every route that talks to
    # :8466 goes through this module, so patch each router that holds a
    # module-level `session_client` reference of its own. The launch
    # routers (apps.py, life_os.py) no longer do since #689 moved their
    # spawn + error-mapping head into _helpers.spawn_session_or_400 —
    # they reach the host only through the `spawn_claude_session` the
    # per-test fakes replace.
    # The screen routes type into a session through the same client.
    from app.webapp.routers.sessions import session_screen as session_screen_router
    from app.webapp.routers.sessions import sessions as sessions_router
    from app.webapp.routers.settings import team_os as team_os_router
    session_mock = _mock_session_client(monkeypatch, [
        sessions_router, board_router, board_chief_router, board_spawn_router,
        misc_router, session_screen_router, session_restart_router, board_lane_router,
    ])

    # Every router holding its own module-level `audit` reference.
    from app.webapp.routers.machine import desktop_screen as desktop_screen_router
    from app.webapp.routers.settings import webauthn as webauthn_router
    audit_mock = _stub_audit(monkeypatch, [
        apps_router, sessions_router, webauthn_router, team_os_router,
        board_router, board_chief_router, desktop_screen_router, session_restart_router, board_lane_router,
    ])

    # WebAuthnGate doesn't touch disk until configured (rp_id + origin set)
    # so default tests are safe. We still stub it for the few endpoints that
    # poke at .configured() to keep behaviour deterministic.
    webauthn_mock = MagicMock()
    webauthn_mock.configured.return_value = False
    monkeypatch.setattr(server_mod, "WebAuthnGate", lambda: webauthn_mock)
    monkeypatch.setattr(server_mod, "_load_js_bundle", lambda app, hashes: None)  # same page with or without Node

    # Build the app fresh. ``create_app()`` calls load_webapp_config /
    # load_app_config / load_registry — all redirected above.
    app = server_mod.create_app()

    # The TestClient is not loopback and the gate fails closed: see the docstring.
    app.state.webapp_config.auth_token = FIXTURE_AUTH_TOKEN
    app.state.webapp_config.auth_password = ""

    from fastapi.testclient import TestClient
    client = TestClient(app, headers=AUTH_HEADER)

    overrides = {
        "session": session_mock,
        "audit": audit_mock,
        "webauthn": webauthn_mock,
        "tmp_registry_path": paths["registry"],
        "tmp_apps_scan_root": paths["apps_scan_root"],
        "tmp_projects_dir": paths["projects_dir"],
        "tmp_webapp_cfg_path": paths["webapp_cfg"],
        "tmp_jobs_path": paths["jobs_cfg"],
        "tmp_jobs_runs_dir": paths["jobs_runs"],
    }
    client.portal = _client_portal  # set, not entered: no app lifespan
    yield client, app, overrides


def _make_team_os(root: Path) -> Path:
    """Build a minimal team-os layout with one skill + identity."""
    skill = root / ".claude" / "skills" / "journal-daily"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: journal-daily\ndescription: Journal from a transcript.\n---\n# journal-daily\n",
        encoding="utf-8",
    )
    (skill / "description.md").write_text("Public blurb.", encoding="utf-8")
    (skill / "memory").mkdir()
    (skill / "memory" / "observations.md").write_text(
        "# obs\n\nprivate note", encoding="utf-8"
    )
    (skill / "conversations").mkdir()
    (skill / "conversations" / "2026-06-01-1917-trial.md").write_text(
        "trial log", encoding="utf-8"
    )
    # The placeholder that keeps an empty conversations/ tracked — must stay
    # un-deletable / un-renameable.
    (skill / "conversations" / ".gitkeep").write_text("", encoding="utf-8")
    identity = root / "identity"
    identity.mkdir()
    (identity / "who-i-am.md").write_text("# who\n\nme", encoding="utf-8")
    return root


@pytest.fixture
def team_os_client(webapp_client, tmp_path):
    """webapp_client with team_os_dir pointed at a temp team-os checkout."""
    client, app, overrides = webapp_client
    team_os = _make_team_os(tmp_path / "team-os")
    app.state.webapp_config.team_os_dir = str(team_os)
    overrides["team_os_dir"] = team_os
    return client, app, overrides
