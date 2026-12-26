"""A throwaway App Launcher Lite with synthetic data, for ``/design-review --synthetic``.

fleet-config's design-review walk must never attach to a real session, so a
session's Chat and Terminal views and every surface that needs data (a session
row, a Board card, a job, an app) can only be measured on an instance nobody
uses. This script is that instance. It speaks the launcher contract
fleet-config's ``capture.SyntheticInstance`` expects: run with this repo's
``.venv`` from the checkout root, it prints ``URL=<base>`` once the webapp
answers, runs until its stdin reaches EOF, then stops everything it started and
deletes its temp tree.

What makes it throwaway, and synthetic only:

* **The code runs from a copy.** ``HEAD`` is exported with ``git archive`` into
  a temp dir, so every ``PROJECT_ROOT``-relative file the webapp reads or writes
  (``config/jobs.json``, ``config/apps.json``, ``webapp/``) is a throwaway one;
  the checkout is never written and its live registries are never read.
* **Every data path is synthetic.** The webapp config points the projects
  folder, Team OS folder and every hook-state file at the temp tree;
  ``USERPROFILE``/``HOME`` point at a synthetic home, so no home-relative reader
  (``~/.copilot``) sees real content; runtime data (the usage log) goes to a temp
  folder.
* **So is the PC.** The webapp is the gate's disposable one
  (``tests/e2e/_disposable_serve.py``), whose ports, CPU load and IP address are invented.
* **GitLab is synthetic too.** ``LAUNCHER_GLAB_CMD`` points the Board's refresh
  at the e2e suite's stand-in ``glab``, which answers every read with an empty
  page and never reaches the network.
* **The instance is disposable.** ``LAUNCHER_SESSION_HOST_PORT`` marks it
  non-canonical (``src/instance_role.py``), so alerts and machine-wide sweeps
  stand down, exactly as for the e2e gate's autoboot webapp.
* **The session is the gate's stub.** A session-host on a free port gets the
  e2e ``copilot.cmd`` shim (``tests/e2e/stub_session.py``) and launches one
  ``--e2e-stub`` echo child; a synthetic Board state row names it by
  ``launcher_session_id``. The row carries no transcript path: what Copilot
  writes to a transcript is probed, not assumed, so none is invented here.

Stdout carries only ``URL=``, ``SESSION=`` and ``ROOT=``; logging goes to
stderr and the two servers log to files under the temp tree.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.webapp.event_loop import LOOP_FACTORY  # noqa: E402
from src import runtime_files  # noqa: E402
from src.clients.glab_cli import GLAB_CMD_ENV  # noqa: E402
from src.git_utils import run_git  # noqa: E402
from src.safe_files.safe_paths import extract_archive
from src.subprocess_flags import NO_WINDOW  # noqa: E402
from tests._credential_hygiene import HOST_STATE_KEYS  # noqa: E402
from tests.e2e._autoboot_env import runtime_data_env  # noqa: E402
from tests.e2e.stub_session import (  # noqa: E402
    STUB_AGENT,
    STUB_FLAG,
    write_claude_shim,
)
from tests.host._synthetic_host import synthetic_host_env  # noqa: E402

logger = logging.getLogger("design_review_synthetic")

LOOPBACK = "127.0.0.1"  # port-host-exempt: the disposable instance binds loopback only
STARTUP_TIMEOUT_S = 60.0
HEARTBEAT_S = 20.0  # keeps the Board row's age reading "now" (under a minute) while the walk runs
STOP_GRACE_S = 10.0
# taskkill walks a process tree and returns in well under a second; 30 s is room
# for a loaded box without letting a wedged call stall the harness teardown.
TASKKILL_TIMEOUT_S = 30
ARCHIVE_TIMEOUT_S = 120
STATE_KEY = "synthetic-demo-conversation"
PROJECT_NAME = "demo-project"


@dataclass
class Paths:
    """Everything the instance reads or writes, all under one temp root."""

    root: Path
    app: Path  # the git-archive copy the servers run from
    data: Path
    home: Path
    project: Path
    state_dir: Path
    webapp_config: Path
    shim_dir: Path
    logs: Path
    runtime_data: Path


def _iso(ts: _dt.datetime) -> str:
    return ts.astimezone(_dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write(path: Path, text: str) -> None:
    runtime_files.make_dirs(path.parent)
    runtime_files.save_text(path, text)


def _json(path: Path, value: object) -> None:
    _write(path, json.dumps(value, indent=2))


def export_head(dest: Path) -> Path:
    """`git archive HEAD` of this checkout, unpacked into `dest`."""
    runtime_files.make_dirs(dest)
    tar = dest.parent / "head.tar"
    if run_git(REPO_ROOT, ["archive", "--format=tar", "-o", str(tar), "HEAD"],
               timeout=ARCHIVE_TIMEOUT_S, warn_on_failure=True) is None:
        raise RuntimeError("git archive HEAD failed")
    extract_archive(tar, dest)
    tar.unlink()
    return dest


def seed(root: Path, app: Path, session_host_port: int, webapp_port: int) -> Paths:
    """Write the synthetic data tree, the copy's registries and the webapp config. Returns the paths."""
    data = root / "data"
    p = Paths(root=root, app=app, data=data, home=root / "home", project=data / "projects" / PROJECT_NAME,
              state_dir=data / "state", webapp_config=app / "config" / "webapp_config.json",
              shim_dir=root / "shim", logs=root / "logs", runtime_data=root / "runtime-data")
    for d in (p.home, p.shim_dir, p.logs, p.runtime_data, root / "audit", root / "uploads", root / "startup"):
        runtime_files.make_dirs(d)

    _write(p.project / "README.md", "# Demo project\n\nA placeholder project for the design review.\n")
    _write(p.project / "webapp.bat", "@echo off\r\necho synthetic demo app\r\n")
    runtime_files.make_dirs(data / "team-os")

    # A schedule so the row shows its Pause item, hence its menu. Display only: a Windows task is
    # registered only by the jobs API's write routes, which the walk never calls.
    _json(app / "config" / "jobs.json", {"jobs": [{
        "id": "synthetic-weekly-report", "name": "Weekly report (synthetic)",
        "script_path": str(data / "jobs" / "weekly_report.py"), "args": "",
        "schedule": {"type": "weekly", "day": "MON", "at": "09:00"}, "visible": True}]})
    _write(data / "jobs" / "weekly_report.py", '"""A synthetic job script; the design review never runs it."""\n')
    _json(app / "config" / "apps.json", {"scan_root": str(data / "projects"), "apps": [{
        "id": "demo-project-webapp", "name": "Demo webapp", "kind": "webapp",
        "bat_path": str(p.project / "webapp.bat"), "added_at": "2026-09-01T00:00:00"}]})

    config: Dict[str, object] = {key: str(p.state_dir / relative) for key, relative in HOST_STATE_KEYS.items()}
    config.update({
        "host": LOOPBACK, "port": webapp_port, "session_host_port": session_host_port,
        "auth_token": secrets.token_urlsafe(24),
        "projects_dir": str(data / "projects"), "apps_scan_root": str(data / "projects"), "projects_ignore": [],
        "team_os_dir": str(data / "team-os"),
    })
    _json(p.webapp_config, config)
    _json(Path(str(config["sessions_state_file"])), {})
    write_claude_shim(p.shim_dir)
    return p


def state_rows(p: Paths, session_id: str) -> Dict[str, Dict[str, object]]:
    """The Board state file's content: one row naming the stub session exactly (`launcher_session_id`)."""
    return {STATE_KEY: {
        "project": PROJECT_NAME, "status": "working", "agent": STUB_AGENT, "cwd": str(p.project),
        "launcher_session_id": session_id,
        "updated_at": _iso(_dt.datetime.now(_dt.timezone.utc)),
    }}


def isolated_env(p: Paths, session_host_port: int) -> Dict[str, str]:
    """The env both servers run under: a synthetic home, throwaway state folders and the stand-in `glab`."""
    env = synthetic_host_env(dict(os.environ), p.root / "synthetic-host")
    env.update({
        "LAUNCHER_SESSION_HOST_PORT": str(session_host_port), "LAUNCHER_WEBAPP_CONFIG": str(p.webapp_config),
        "LAUNCHER_AUDIT_DIR": str(p.root / "audit"), "LAUNCHER_UPLOAD_ROOT": str(p.root / "uploads"),
        "LAUNCHER_STARTUP_DIR": str(p.root / "startup"), "PYTHONUTF8": "1",
        "CLAUDE_HOOKS_STATE_DIR": str(p.state_dir),
        GLAB_CMD_ENV: json.dumps([sys.executable, str(p.app / "tests" / "e2e" / "_synthetic_glab.py")]),
        **runtime_data_env(p.runtime_data),
    })
    return env


def free_port() -> int:
    with socket.socket() as s:
        s.bind((LOOPBACK, 0))
        return int(s.getsockname()[1])


def _spawn(argv: List[str], cwd: Path, env: Dict[str, str], log_path: Path) -> subprocess.Popen:
    log = runtime_files.open_for_write(log_path, "w", encoding="utf-8", errors="replace")
    return subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT, creationflags=NO_WINDOW)


def _wait(check: Callable[[], bool], what: str, proc: subprocess.Popen, timeout: float = STARTUP_TIMEOUT_S) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{what} exited ({proc.returncode}) before it was ready")
        if check():
            return
        time.sleep(0.5)
    raise RuntimeError(f"{what} not ready within {timeout:g}s")


def _listening(port: int) -> bool:
    try:
        with socket.create_connection((LOOPBACK, port), timeout=1):
            return True
    except OSError:
        return False


def _healthy(base: str) -> bool:
    try:
        # security-exempt: base is the disposable instance this script booted on 127.0.0.1.
        with urllib.request.urlopen(f"{base}/healthz", timeout=2) as res:  # must-use-exempt: stdlib poll in a standalone script
            return res.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _post(url: str, body: Dict[str, object], timeout: float) -> Dict[str, object]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    # security-exempt: both callers pass a URL on the disposable session-host this script booted on 127.0.0.1.
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8") or "{}")


def launch_stub_session(session_host_port: int, project: Path) -> str:
    """One `--e2e-stub` PTY session on the disposable session-host, as the e2e fixture launches it."""
    res = _post(f"http://{LOOPBACK}:{session_host_port}/sessions",
                {"project_dir": str(project), "name": PROJECT_NAME, "flags": STUB_FLAG, "agent": STUB_AGENT},
                timeout=60)
    sid = str(res.get("session_id") or "")
    if not sid:
        raise RuntimeError(f"stub session launch returned no session_id: {str(res)[:200]}")
    return sid


def stop_process(proc: subprocess.Popen, what: str) -> None:
    """Terminate one server this script started; its process tree only if it does not exit."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=STOP_GRACE_S)
        return
    except subprocess.TimeoutExpired:
        pass
    logger.warning("⚠️ %s (pid %s) did not stop; killing its process tree", what, proc.pid)
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                creationflags=NO_WINDOW,
                timeout=TASKKILL_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            logger.error("❌ taskkill of %s (pid %s) did not finish within %ss", what, proc.pid, TASKKILL_TIMEOUT_S)
    else:
        proc.kill()
    try:
        proc.wait(timeout=STOP_GRACE_S)
    except subprocess.TimeoutExpired:
        logger.error("❌ %s (pid %s) is still running after a tree kill", what, proc.pid)


def remove_tree(root: Path) -> bool:
    """Delete the temp tree; a file a just-exited child still holds gets a few seconds."""
    for _ in range(10):
        shutil.rmtree(root, ignore_errors=True)
        if not root.exists():
            return True
        time.sleep(1)
    logger.warning("⚠️ could not remove %s entirely", root)
    return False


def run() -> int:
    root = Path(tempfile.mkdtemp(prefix="al-lite-design-synthetic-"))
    procs: List[tuple] = []
    session_host_port = sid = None
    try:
        app = export_head(root / "app")
        session_host_port, webapp_port = free_port(), free_port()
        p = seed(root, app, session_host_port, webapp_port)
        env = isolated_env(p, session_host_port)

        host_env = {**env, "PATH": f"{p.shim_dir}{os.pathsep}{env.get('PATH', '')}"}
        host = _spawn([sys.executable, str(app / "scripts" / "launcher.py"), "session-host", "--port", str(session_host_port)],
                      app, host_env, p.logs / "session-host.log")
        procs.append((host, "session-host"))
        _wait(lambda: _listening(session_host_port), "session-host", host)
        sid = launch_stub_session(session_host_port, p.project)
        state_file = Path(str(json.loads(p.webapp_config.read_text(encoding="utf-8"))["sessions_state_file"]))
        _json(state_file, state_rows(p, sid))
        logger.info("ℹ️ stub session %s on the session-host at :%s", sid, session_host_port)

        webapp = _spawn([sys.executable, "-m", "tests.e2e._disposable_serve", "--host", LOOPBACK,
                         "--port", str(webapp_port), "--log-level", "warning", "--loop", LOOP_FACTORY],
                        app, env, p.logs / "webapp.log")
        procs.append((webapp, "webapp"))
        base = f"http://{LOOPBACK}:{webapp_port}"
        _wait(lambda: _healthy(base), "webapp", webapp)

        print(f"ROOT={root}", flush=True)
        print(f"SESSION={sid}", flush=True)
        print(f"URL={base}", flush=True)
        logger.info("✅ synthetic instance ready at %s; stops when stdin closes", base)

        closed = threading.Event()
        threading.Thread(target=lambda: (sys.stdin.read(), closed.set()), daemon=True).start()
        while not closed.wait(HEARTBEAT_S):
            _json(state_file, state_rows(p, sid))
        return 0
    except Exception as exc:  # noqa: BLE001 — every failure is reported, then cleaned up below
        logger.error("❌ synthetic instance failed: %s", exc)
        return 1
    finally:
        if sid and session_host_port:
            try:
                _post(f"http://{LOOPBACK}:{session_host_port}/sessions/{sid}/stop", {}, timeout=15)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                logger.warning("⚠️ could not stop the stub session %s: %s", sid, exc)
        for proc, what in reversed(procs):
            stop_process(proc, what)
        if remove_tree(root):
            logger.info("ℹ️ removed %s", root)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
