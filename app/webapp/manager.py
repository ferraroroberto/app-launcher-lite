"""Webapp process manager — adopt-or-spawn for the webapp server.

Mirrors a sibling app's manager: status() probes /healthz and the TCP port,
start() adopts an already-listening webapp or spawns one, stop() only
terminates a process this manager owns. Adoption needs the process holding
the port to run from this checkout: a second clone on the same port answers
/healthz just the same, and adopting it would leave the other tree serving.

Health is a multi-state fact, not a boolean. A wedged uvicorn still
LISTENs, so "the port accepts a connection" cannot establish that the webapp
is serving - it only rules out "nothing is there". Folding that into
``running=True`` is what let start() adopt a wedge and report it ready, and
made restart() refuse it with the wrong reason ("started externally"); the
sibling ``app/tray/watchdog.py`` exists because that conflation hid the
wedge for hours. So ``WebappStatus.health`` reports ``answering``,
``bound_not_answering`` (honestly unknown - a connection succeeded and
/healthz did not answer) or ``down``, ``running`` is True only for
``answering``, and every caller branches on ``health`` explicitly rather than
testing ``running`` for truth.

A fourth state, ``tls_rejected``, says the TLS handshake with the port failed: a
process is there and talking, so it is not evidence of a dead webapp, and the
self-heal never restarts on it.

Used by the tray so launching `tray.bat` brings the webapp up.
Standalone `scripts/webapp.bat` is the "server only, no tray" alternative.
"""

from __future__ import annotations

import logging
import os
import socket
import ssl
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from app.tray.single_instance import cross_process_lock
from app.webapp.event_loop import LOOP_FACTORY
from app.webapp.serve import HYPERCORN, SERVERS
from app.webapp.serve_modes import SERVE_MODES_MODULE, ServePlan, serve_plan
from src.app_config import DEFAULT_WEBAPP_PORT, webapp_port
from src.diagnostics import listener_pids
from src.launching.child_stop import is_alive, stop_child
from src.launching.process_checkout import FOREIGN, OURS, port_owner
from src.monitoring import webapp_stderr
from src.subprocess_flags import NO_WINDOW, NO_WINDOW_NEW_GROUP
from src.webapp_settings.values import ALL_INTERFACES, DEFAULT_HOST

logger = logging.getLogger(__name__)

OWNERSHIP_NONE = "none"
OWNERSHIP_OURS = "ours"
OWNERSHIP_EXTERNAL = "external"

# `WebappStatus.health` - what a probe could actually establish.
HEALTH_ANSWERING = "answering"            # /healthz returned 200
HEALTH_BOUND_NOT_ANSWERING = "bound_not_answering"  # port accepts, /healthz does not
HEALTH_TLS_REJECTED = "tls_rejected"      # port accepts, this side refused its TLS
HEALTH_DOWN = "down"                      # nothing is listening
# Something holds the port, and whether it is serving could not be established.
HEALTH_UNCONFIRMED = (HEALTH_BOUND_NOT_ANSWERING, HEALTH_TLS_REJECTED)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
# A renewal asks Tailscale for a new certificate over the network; 90 s is an
# admitted guess at the slowest renewal worth waiting for before startup.
TAILSCALE_CERT_CHECK_TIMEOUT_S = 90

# A loopback connect to a bound port completes at once, so this only bounds the
# wait on a closed one (a judged value, not a measured one).
_PORT_PROBE_TIMEOUT_S = 0.2

# A killed process ends in milliseconds; past this Windows is not letting go of it.
KILL_WAIT_S = 10


@dataclass(frozen=True)
class WebappManagerConfig:
    """Runtime knobs read from config/config.json's `webapp` section."""

    enabled: bool = True
    host: str = DEFAULT_HOST
    port: int = DEFAULT_WEBAPP_PORT
    startup_timeout_seconds: float = 15.0
    request_timeout_seconds: float = 1.0
    poll_interval_seconds: float = 0.4
    # `uvicorn` is the HTTP/1.1 fallback if HTTP/2 misbehaves.
    server: str = HYPERCORN


@dataclass(frozen=True)
class ProbeVerdict:
    """One health probe: the ``HEALTH_*`` state, why each scheme missed, and how long it took."""

    health: str
    why: str
    ms: int

    def text(self) -> str:
        return f"state={self.health} in {self.ms}ms" + (f" ({self.why})" if self.why else "")


@dataclass
class WebappStatus:
    # True only when /healthz answered. "Bound but not answering" is NOT
    # running - read `health` for that, never `running` alone.
    running: bool
    ownership: str
    health: str
    pid: Optional[int]
    port: int
    base_url: str
    detail: str


def load_config(raw: Optional[Dict[str, Any]] = None) -> WebappManagerConfig:
    raw = raw or {}
    server = str(raw.get("server", HYPERCORN))
    if server not in SERVERS:
        # A typo must not quietly pick a server, nor surface later as a
        # child that exits on its argv and "never answered /healthz".
        raise ValueError(
            f"❌ config.json webapp.server is {server!r}; expected one of {', '.join(SERVERS)}"
        )
    return WebappManagerConfig(
        enabled=bool(raw.get("enabled", True)),
        host=str(raw.get("host", DEFAULT_HOST)),
        port=webapp_port(raw),
        startup_timeout_seconds=float(raw.get("startup_timeout_seconds", 15.0)),
        request_timeout_seconds=float(raw.get("request_timeout_seconds", 1.0)),
        poll_interval_seconds=float(raw.get("poll_interval_seconds", 0.4)),
        server=server,
    )


def cert_paths(project_root: Optional[Path] = None) -> Optional[tuple[Path, Path]]:
    root = project_root or PROJECT_ROOT
    cert = root / "webapp" / "certificates" / "cert.pem"
    key = root / "webapp" / "certificates" / "key.pem"
    if cert.exists() and key.exists():
        return cert, key
    return None


def current_serve_plan() -> ServePlan:
    """What the next start serves: Settings > Serve over and the pair on disk."""
    from src.webapp_config import load_webapp_config

    cfg = load_webapp_config()
    return serve_plan(cfg.serve_over, cfg.serve_http_port, cert_paths())


def probe_host(host: str) -> str:
    """The address this PC dials to reach a webapp bound to ``host``."""
    return "127.0.0.1" if host == ALL_INTERFACES else host


def probe_url(scheme: str, host: str, port: int) -> str:
    return f"{scheme}://{probe_host(host)}:{port}"


def _rejected_tls(exc: BaseException) -> bool:
    """True for a failed TLS handshake; False when the peer only hung up in the middle of one."""
    if not isinstance(exc, requests.exceptions.SSLError):
        return False
    link: Optional[BaseException] = exc
    seen: set[int] = set()
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        reason = getattr(link, "reason", None)
        if isinstance(link, (ssl.SSLEOFError, ssl.SSLZeroReturnError)):
            return False
        inner = reason if isinstance(reason, BaseException) else next(
            (arg for arg in link.args if isinstance(arg, BaseException)), None)
        link = inner or link.__cause__ or link.__context__
    return True


def check_tailscale_cert() -> None:
    """Auto-renew a Tailscale cert expiring within 30 days, before uvicorn
    binds. No-op on a self-signed cert or when no
    cert exists; best-effort — a cert problem must never block startup.
    """
    script = PROJECT_ROOT / "scripts" / "gen_tailscale_cert.py"
    if not script.exists() or cert_paths() is None:
        return
    try:
        result = subprocess.run(
            [sys.executable, str(script), "--check"],
            capture_output=True,
            text=True,
            timeout=TAILSCALE_CERT_CHECK_TIMEOUT_S,
            cwd=str(PROJECT_ROOT),
            creationflags=NO_WINDOW,
        )
        out = (result.stdout or "").strip()
        if out:
            logger.info(f"🔐 tailscale cert check: {out}")
    except Exception as exc:
        logger.warning(f"⚠️  tailscale cert check failed (ignored): {exc}")


class WebappManager:
    def __init__(self, config: Optional[WebappManagerConfig] = None) -> None:
        self.config = config or WebappManagerConfig()
        self._proc: Optional[subprocess.Popen] = None
        # The last process spawned here, kept when stop() lets go of `_proc`: a stop
        # that raised leaves it alive, and the open handle keeps its pid from being reused.
        self._spawned: Optional[subprocess.Popen] = None
        #: Runs before every spawn, inside the start lock; the tray checks the packages here.
        self.before_spawn: Optional[Callable[[], None]] = None
        self._plan: Optional[ServePlan] = None
        self._session = requests.Session()
        # probe-fake-exempt: comment-only change, the probe itself is untouched
        # security-exempt: this launcher's own webapp on 127.0.0.1, whose certificate names the tailnet host
        self._session.verify = False
        # REQUESTS_CA_BUNDLE overrides a session's verify=False, and a proxy variable
        # would route loopback away: neither may decide whether this webapp is healthy.
        self._session.trust_env = False
        try:
            import urllib3
            from urllib3.exceptions import InsecureRequestWarning

            urllib3.disable_warnings(InsecureRequestWarning)
        except Exception:
            pass

    @property
    def scheme(self) -> str:
        # The plan this manager spawned with; an adopted webapp's is not
        # observable, so it reads what a start would serve now.
        return (self._plan or current_serve_plan()).scheme

    @property
    def base_url(self) -> str:
        return probe_url(self.scheme, self.config.host, self.config.port)

    def is_reachable(self) -> bool:
        return self._ask_healthz()[0] == HEALTH_ANSWERING

    def _ask_healthz(self) -> Tuple[Optional[str], str]:
        """``(state, why)`` of a /healthz request over HTTPS, then HTTP.

        The state is ``None`` when neither answered and TLS was not what refused:
        only the port check can then tell a silent webapp from an absent one.
        """
        misses: List[str] = []
        rejected = spoke_http = False
        for scheme in ("https", "http"):
            url = probe_url(scheme, self.config.host, self.config.port) + "/healthz"
            try:
                # security-exempt: a GET of this webapp's own /healthz at the host and port its manager
                # config names; the answer only decides reachable or not.
                r = self._session.get(url, timeout=self.config.request_timeout_seconds)
                if r.status_code == 200:
                    return HEALTH_ANSWERING, ""
                spoke_http = True
                misses.append(f"{scheme}: HTTP {r.status_code}")
            except requests.RequestException as exc:
                # A plain-HTTP webapp fails the handshake too, then answers over HTTP.
                rejected = rejected or _rejected_tls(exc)
                misses.append(f"{scheme}: {type(exc).__name__}")
        why = ", ".join(misses)
        return (HEALTH_TLS_REJECTED if rejected and not spoke_http else None), why

    def child_exit_code(self) -> Optional[int]:
        """Exit code of the webapp process this manager spawned, once it has exited.

        ``None`` while it runs, and when this manager spawned nothing (an
        adopted webapp's exit is not observable from here)."""
        if self._proc is None:
            return None
        try:
            return self._proc.poll()
        except OSError:
            return None  # the handle is unusable, so its exit code cannot be read

    def child_pid(self) -> Optional[int]:
        """Pid of the webapp process this manager spawned while it is alive.

        Unlike ``status().pid`` this is set from the moment of the spawn, before
        the port is bound, which is when a respawn guard needs it.
        """
        if self._proc is None or not is_alive(self._proc):
            return None
        return self._proc.pid

    def is_port_in_use(self) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(_PORT_PROBE_TIMEOUT_S)
            return s.connect_ex((probe_host(self.config.host), self.config.port)) == 0

    def probe_health(self) -> str:
        """What a probe can establish right now - never more than that.

        A successful TCP connect is evidence that *something* holds the
        port, and nothing more; only a /healthz round-trip shows the webapp
        is serving. The middle states are reported as themselves.
        """
        return self.probe().health

    def probe(self) -> ProbeVerdict:
        """:meth:`probe_health` with its reason and latency, for the log."""
        began = time.monotonic()
        health, why = self._ask_healthz()
        if health is None:
            health = HEALTH_BOUND_NOT_ANSWERING if self.is_port_in_use() else HEALTH_DOWN
        return ProbeVerdict(health, why, round(1000 * (time.monotonic() - began)))

    def status(self) -> WebappStatus:
        running_here = self._proc is not None and is_alive(self._proc)
        health = self.probe_health()

        if health == HEALTH_ANSWERING:
            if running_here:
                return WebappStatus(
                    running=True,
                    ownership=OWNERSHIP_OURS,
                    health=health,
                    pid=self._proc.pid,
                    port=self.config.port,
                    base_url=self.base_url,
                    detail="running (started by this process)",
                )
            return WebappStatus(
                running=True,
                ownership=OWNERSHIP_EXTERNAL,
                health=health,
                pid=None,
                port=self.config.port,
                base_url=self.base_url,
                detail="running (external — adopted)",
            )
        if health in HEALTH_UNCONFIRMED:
            # Deliberately NOT running: health could not be established, and
            # an unresolved probe is its own state, never a pass. Ownership is
            # still known - a wedge we spawned is ours to stop and restart,
            # one we did not is not ours to touch.
            return WebappStatus(
                running=False,
                ownership=OWNERSHIP_OURS if running_here else OWNERSHIP_EXTERNAL,
                health=health,
                pid=self._proc.pid if running_here else None,
                port=self.config.port,
                base_url=self.base_url,
                detail=(
                    f"bound on :{self.config.port} but not answering /healthz — health unknown"
                    if health == HEALTH_BOUND_NOT_ANSWERING
                    else f"serving on :{self.config.port} but its TLS was rejected — health unknown"
                ),
            )
        return WebappStatus(
            running=False,
            ownership=OWNERSHIP_NONE,
            health=HEALTH_DOWN,
            pid=None,
            port=self.config.port,
            base_url=self.base_url,
            detail="not running",
        )

    def start(self, wait: bool = True) -> WebappStatus:
        if not self.config.enabled:
            logger.info("ℹ️  Webapp is disabled in config (webapp.enabled=false)")
            return self.status()

        # Race-safe adopt-or-spawn: serialize the
        # status()-then-Popen critical section across processes so two trays
        # starting at once cannot both spawn uvicorn. The loser blocks, then
        # re-checks below and adopts the now-listening webapp. The lock is held
        # through wait_until_ready so a serialized caller sees a bound port.
        # cross_process_lock fails open (Windows mutex glitch / non-Windows), so
        # it never blocks startup. Vendored byte-identical from the scaffold.
        with cross_process_lock(rf"Global\app-launcher-lite-webapp-start-{self.config.port}"):
            current = self.status()
            if current.health in HEALTH_UNCONFIRMED:
                # Something holds the port and will not say whether it is
                # serving. Adopting it would report a wedge as "ready";
                # spawning over it would just fail to bind. Give it the same
                # budget a fresh spawn gets, then say exactly what is unknown.
                current = self._await_answer()
            if current.health in HEALTH_UNCONFIRMED:
                raise RuntimeError(
                    f"❌ webapp on :{self.config.port} is bound but did not answer "
                    f"/healthz (health={current.health}) within {self.config.startup_timeout_seconds}s"
                    + (
                        " (this process spawned it)"
                        if current.ownership == OWNERSHIP_OURS
                        else ""
                    )
                    + " — health could not be established, so it was neither "
                    "adopted nor replaced. Restart with tray.bat --restart."
                )
            if current.running and current.ownership == OWNERSHIP_OURS:
                logger.info(f"ℹ️  Webapp already {current.detail}")
                return current
            if current.running:
                self._refuse_another_checkout()
                logger.info(f"🔗 Adopting external webapp at {current.base_url}")
                return current

            if self.before_spawn is not None:
                self.before_spawn()
            check_tailscale_cert()
            cmd = self._build_command()
            logger.info(f"🚀 Starting webapp: {' '.join(cmd)}")

            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"

            log_handle = webapp_stderr.open_for_spawn()
            try:
                popen_kwargs: Dict[str, Any] = dict(
                    cwd=str(PROJECT_ROOT),
                    stdout=log_handle or subprocess.DEVNULL,
                    stderr=subprocess.STDOUT if log_handle else subprocess.DEVNULL,
                    env=env,
                    creationflags=NO_WINDOW_NEW_GROUP,
                )
                self._proc = self._spawned = subprocess.Popen(cmd, **popen_kwargs)
            except FileNotFoundError as exc:
                raise RuntimeError(f"❌ python launcher not found: {exc}") from exc
            except Exception as exc:
                raise RuntimeError(f"❌ failed to launch webapp: {exc}") from exc
            finally:
                # The child has its own duplicate of the handle.
                if log_handle is not None:
                    log_handle.close()

            if wait:
                self.wait_until_ready()
            return self.status()

    def restart(self, wait: bool = True) -> WebappStatus:
        status = self.status()
        # Distinct conditions get distinct messages: "someone else's healthy
        # webapp" and "a wedge nobody here owns" are different problems with
        # different remedies, and the old code reported both as the first.
        if (
            status.health in HEALTH_UNCONFIRMED
            and status.ownership == OWNERSHIP_EXTERNAL
        ):
            raise RuntimeError(
                f"❌ webapp on :{self.config.port} is bound but not answering /healthz, "
                "and this process did not start it — health could not be established, "
                "so it was not restarted. Reclaim the port with tray.bat --restart."
            )
        if status.running and status.ownership == OWNERSHIP_EXTERNAL:
            raise RuntimeError(
                "Webapp is running but was started externally — cannot restart from here"
            )
        # Ownership, not `running`: a wedge we spawned is not running by the
        # honest definition, and still has to be stopped before the respawn.
        if status.ownership == OWNERSHIP_OURS:
            self.stop()
        return self.start(wait=wait)

    def stop(self) -> WebappStatus:
        status = self.status()
        if status.ownership == OWNERSHIP_EXTERNAL:
            if status.health in HEALTH_UNCONFIRMED:
                logger.info(
                    f"✋ Leaving the external process on :{self.config.port} alone "
                    "(bound, not answering — not ours to kill)"
                )
            else:
                logger.info("✋ Leaving external webapp running (not ours)")
            return status
        # `self._proc`, not `status.running`: a process we spawned that has
        # stopped answering still has to be terminated, and that is exactly
        # the case `running` no longer covers.
        if self._proc is None:
            return status

        child, self._proc = self._proc, None
        stop_child(child, "webapp")

        # Re-probe rather than assert: our process may be gone and something
        # else still hold the port, and "stopped" would be a claim this
        # method never checked - the same shape of lie the tri-state fixes.
        after = self.status()
        if after.health != HEALTH_DOWN:
            return after
        return WebappStatus(
            running=False,
            ownership=OWNERSHIP_NONE,
            health=HEALTH_DOWN,
            pid=None,
            port=self.config.port,
            base_url=self.base_url,
            detail="stopped",
        )

    def kill_child(self) -> Optional[int]:
        """Kill the last process this manager launched and return its pid; ``None`` when none is alive.

        Acts on the process handle, never on a port, a name or a stored pid, so
        nothing this manager did not launch can be hit. Raises when it outlives
        the wait; a handle that no longer works is logged, never raised.
        """
        child, self._proc = self._spawned, None
        if child is None or not is_alive(child):
            return None
        logger.warning(f"🛑 Killing webapp (pid={child.pid})")
        try:
            child.kill()
            child.wait(timeout=KILL_WAIT_S)
        except OSError as exc:
            # The respawn guard checks the pid itself before any second copy starts.
            state = "still listed" if is_alive(child) else "already gone"
            logger.info(f"ℹ️ webapp pid {child.pid}: kill raised {exc}; process {state}")
        return child.pid

    def _build_command(self) -> List[str]:
        plan = current_serve_plan()
        self._plan = plan
        if plan.warning:
            logger.warning(f"⚠️ {plan.warning}")
        module = "app.webapp.serve"
        if plan.http_port is not None:
            module = SERVE_MODES_MODULE
            logger.info(f"ℹ️ serving HTTPS on {self.config.port} and plain HTTP on {plan.http_port}")
        py = sys.executable
        cmd: List[str] = [
            py,
            # A hard crash leaves its stack in webapp-stderr.log.
            "-X",
            "faulthandler",
            "-m",
            module,
            "--host",
            self.config.host,
            "--port",
            str(self.config.port),
            "--log-level",
            "warning",
            "--server",
            self.config.server,
            "--loop",
            LOOP_FACTORY,
        ]
        if plan.certs is not None:
            cert, key = plan.certs
            cmd.extend(["--ssl-keyfile", str(key), "--ssl-certfile", str(cert)])
        if plan.http_port is not None:
            cmd.extend(["--http-port", str(plan.http_port)])
        return cmd

    def _refuse_another_checkout(self) -> None:
        """Raise unless the process answering on the port runs from this checkout."""
        owner = port_owner(self.config.port, PROJECT_ROOT)
        logger.info(f"ℹ️  webapp port owner: {owner.state} ({owner.detail})")
        if owner.state == OURS:
            return
        if owner.state == FOREIGN:
            raise RuntimeError(
                f"❌ webapp {owner.detail}, not this "
                f"checkout ({PROJECT_ROOT}), so it was not adopted. Stop that copy, or run "
                "tray.bat --restart --replace-other-checkout from this checkout."
            )
        raise RuntimeError(
            f"❌ webapp on :{self.config.port} answers, but which checkout serves it could not "
            f"be confirmed ({owner.detail}), so it was not adopted."
        )

    def _await_answer(self) -> WebappStatus:
        """Re-probe a bound-but-silent port for the startup budget.

        A uvicorn that has bound and not yet finished booting is
        indistinguishable from a wedged one at a single instant, so the
        middle state gets the same grace a fresh spawn would - and is
        reported unresolved only once that budget is spent.
        """
        deadline = time.time() + self.config.startup_timeout_seconds
        while time.time() < deadline:
            time.sleep(self.config.poll_interval_seconds)
            status = self.status()
            if status.health not in HEALTH_UNCONFIRMED:
                return status
        return self.status()

    def _port_holder_detail(self) -> str:
        """Who holds the port, as a clause for a failed start's log line.

        A bind failure (Windows ``WinError 10013``: the port is held exclusively
        or sits in an excluded range) reads only as "did not become ready" here;
        the child's own error is in ``webapp-stderr.log``. Its exit code plus the
        listener pids say who had the port at that moment.
        """
        pids = listener_pids(self.config.port)
        if pids is None:
            holder = "port holder could not be read"
        elif pids:
            holder = f"listening pid(s) {', '.join(str(pid) for pid in pids)}"
        else:
            holder = "nothing is listening"
        code = self.child_exit_code()
        child = "spawned webapp still running" if code is None else f"spawned webapp exited {code}"
        return f"port {self.config.port}: {holder}; {child}"

    def wait_until_ready(self) -> None:
        deadline = time.time() + self.config.startup_timeout_seconds
        while time.time() < deadline:
            if self.child_pid() is None:
                logger.error(f"❌ webapp exited before becoming ready ({self._port_holder_detail()})")
                raise RuntimeError("❌ webapp uvicorn exited before becoming ready")
            if self.is_reachable():
                logger.info(f"✅ Webapp ready at {self.base_url}")
                return
            time.sleep(self.config.poll_interval_seconds)
        logger.error(
            f"❌ webapp not ready within {self.config.startup_timeout_seconds}s "
            f"({self._port_holder_detail()})"
        )
        raise RuntimeError(
            f"❌ webapp did not become ready within "
            f"{self.config.startup_timeout_seconds}s"
        )
