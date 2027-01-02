"""Move one repo's pin to a target version, in the repo's own checkout, and let its gate decide.

The steps, in order (docs/jobs/package-sync.md has the table of outcomes):

1. Preflight (:mod:`src.package_sync.preflight`): anything off skips the repo.
2. Skip a repo whose ``.fleet.toml`` table cannot be read: its gate and base branch would be guesses.
   Fetch ``origin`` and fast-forward a base that is only behind it (:mod:`src.package_sync.origin`).
   An ``==`` pin carrying a ``--hash`` is skipped, and one fails here when pip has no package
   index configured for it (:mod:`src.package_sync.index_pin`).
3. Cut ``package-sync/<package>-v<version>`` off the base, move the one pin line and commit it. A
   branch of that name from an earlier run is cut again only when it holds nothing but that run's
   pin commit, here and, where a merge request carried it, on GitLab.
4. Install the pin into the repo's own ``.venv``.
5. Run the repo's gate: exit 0 passes, exit 3 or a timeout is unknown, anything else fails,
   naming the stage that printed the failure. An unknown gate runs once more on the same branch
   when the computer is quiet and the checkout is still free; a failed gate never does.
6. The fleet's one merge rule, ``merge_decision`` (a byte copy in :mod:`src.package_sync._vendored`),
   says whether the move merges, from the gate's result and whether the release has its changelog entry.
   A repo whose ``origin`` is on GitLab merges
   through a merge request (Team Mirror's forge helper); any other repo merges locally and pushes
   the base to its ``origin`` when it has one. No deploy. A merged move of a runtime package whose
   app is running says how it can be restarted (:mod:`src.package_sync.restart`); nothing restarts
   here. A checkout someone else moved while the gate ran, or a session gone mid-turn, is never merged.
7. Otherwise the branch stays. A move whose pin was never committed leaves
   nothing: the requirements file is put back and the empty branch is removed.

Whatever the outcome, the checkout ends on its base branch, and a ``.venv`` left holding the
new version by a move that did not merge is put back to the base's pin.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src import runtime_files
from src.git_utils import run_git_proc
from src.installer import venv_python
from src.launching import ps_script
from src.package_sync import failure, index_pin, journal, preflight
from src.package_sync._vendored import bump
from src.package_sync.origin import base_of, catch_up
from src.package_sync.pins import bump_kind, is_index_spec, pin_spec, repin
from src.package_sync.repos import PinnedRepo
from src.package_sync.superseded import drop_waiting
from src.safe_files.safe_redact import redact
from src.subprocess_flags import NO_WINDOW
from src.team_mirror import forge

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover - psutil is a declared dependency
    psutil = None  # type: ignore

logger = logging.getLogger(__name__)

MERGED, OPEN, FAILED, SKIPPED, UNKNOWN, CURRENT = "merged", "open", "failed", "skipped", "unknown", "current"
BRANCH_PREFIX = "package-sync/"
#: A pip install of one wheel over HTTPS; past this the install is a failure, never waited on.
INSTALL_TIMEOUT_S = 900
#: A git write or a push.
GIT_TIMEOUT_S = 120
#: Gate exit code for "could not establish the result": never a pass.
GATE_UNKNOWN_EXIT = 3
_STAGE_LINE = re.compile(r"\bFAIL(ED)?\b|\bCONFIG ERROR\b")
_RESULT_LINE = re.compile(r"GATE-RESULT")
_STAGE_CHARS = 200
#: The same packages as :mod:`src.package_sync.pins`, as the shared release reader describes them.
_RELEASES = {p.name: p for p in (bump.RATCHETS, bump.HELPERS)}


@dataclass
class Context:
    """What one run lends each move: the readers it may fake in a test, and where it writes."""

    sessions: Callable[[], Optional[List[Dict[str, Any]]]]
    processes: Callable[[], Optional[List[preflight.ProcessRow]]] = field(default_factory=lambda: preflight.process_rows)
    gitlab_host: str = ""
    gitlab_group: str = ""  # whose projects get their superseded bot merge requests closed; empty closes none
    run: int = 0
    journal_file: Optional[Path] = None
    own_root: Optional[Path] = None  # this app's own checkout, restarted through its own sheet
    log_dir: Optional[Path] = None
    extra_env: Dict[str, str] = field(default_factory=dict)
    #: Waits for a quiet computer; empty when it is, else why an unknown gate is not run again.
    quiet: Callable[[], str] = lambda: "the computer's load is not read here"
    say: Callable[[str], None] = lambda step: None  # tells the watcher what the move is doing; no path or host in it


@dataclass
class Result:
    repo: str
    name: str
    package: str
    pinned: str
    target: str
    outcome: str
    reason: str = ""
    kind: str = ""
    stage: str = ""
    url: str = ""
    branch: str = ""
    restart: str = ""  # "self", "tray" or "manual" when a running app still holds the old version
    mrs: List[Dict[str, Any]] = field(default_factory=list)  # the bot's superseded merge requests: closed or unknown
    checks: List[str] = field(default_factory=list)  # what failed; empty on a failure means it was not read
    gate_failed: bool = False  # the repo's gate ran and said no, as opposed to an earlier step failing
    cause: str = ""  # why a kept branch has no gate result
    next_step: str = ""  # the one thing to do about an unknown result

    def to_dict(self) -> Dict[str, Any]:
        out = {
            "id": self.repo, "name": self.name, "package": self.package, "from": self.pinned,
            "to": self.target, "outcome": self.outcome, "reason": self.reason, "kind": self.kind,
            "stage": self.stage, "url": self.url, "branch": self.branch, "restart": self.restart,
            "mrs": self.mrs, "checks": self.checks, "gate_failed": self.gate_failed,
            "cause": self.cause, "next_step": self.next_step, "fix_prompt": "",
        }
        # A move that kept its branch is one somebody can repair.
        if self.branch and self.outcome == FAILED:
            out["fix_prompt"] = failure.fix_prompt(out)
        elif self.branch and self.outcome == UNKNOWN and self.cause:
            out["fix_prompt"] = failure.unknown_prompt(out)
        return out


class _StepError(RuntimeError):
    pass


def _git(repo: Path, args: Sequence[str], step: str, *, network: bool = False) -> str:
    proc = run_git_proc(repo, list(args), timeout=GIT_TIMEOUT_S, no_prompt=network)
    if proc is None:
        raise _StepError(f"{step}: git did not finish")
    if proc.returncode != 0:
        lines = [line.strip() for line in (proc.stderr or proc.stdout or "").splitlines() if line.strip()]
        raise _StepError(f"{step}: {lines[-1] if lines else 'exit ' + str(proc.returncode)}")
    return proc.stdout.strip()


def child_env(ctx: Context, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The webapp's environment without its own interpreter settings, so the repo's tools are its own."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
    env.update({"PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "GIT_TERMINAL_PROMPT": "0"})
    env.update(ctx.extra_env)
    env.update(extra or {})
    return env


def _kill_tree(pid: int) -> None:
    if psutil is None:
        return
    try:
        parent = psutil.Process(pid)
        for child in parent.children(recursive=True):
            child.kill()
        parent.kill()
    except psutil.Error:
        pass


def run_command(argv: Sequence[str], cwd: Path, timeout: int, log: Optional[Path], ctx: Context,
         extra_env: Optional[Dict[str, str]] = None) -> Tuple[Optional[int], str]:
    """Run a command to its end; (exit code or None on a timeout or a spawn failure, its output)."""
    try:
        proc = subprocess.Popen(
            list(argv), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", env=child_env(ctx, extra_env), creationflags=NO_WINDOW,
        )
    except OSError as exc:
        return None, f"{argv[0]} could not run: {exc}"
    try:
        out, _ = proc.communicate(timeout=timeout)
        code: Optional[int] = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_tree(proc.pid)
        out, _ = proc.communicate()
        out = (out or "") + f"\n{failure.STOPPED} {timeout} s\n"
        code = None
    if log is not None:
        try:
            runtime_files.make_dirs(log.parent)
            runtime_files.save_text(log, out or "")
        except (OSError, ValueError) as exc:
            logger.warning("⚠️ package sync: could not keep the output in %s (%s)", log, exc)
    return code, out or ""


def gate_argv(row: PinnedRepo) -> Tuple[List[str], Dict[str, str], str]:
    """The repo's gate, its extra environment and a short name: the table's, else its verify script, else its ratchets.

    The verify script starts through :mod:`src.launching.ps_script`, which honours the machine's execution policy.
    """
    py = str(venv_python(row.path))
    if row.settings.gate:
        return [g.replace("{python}", py) for g in row.settings.gate], {}, f"the [{row.package.table}] gate"
    script = row.path / "scripts" / "verify-before-ship.ps1"
    if script.is_file() and sys.platform == "win32":
        argv, env = ps_script.script_command(script, policy=ps_script.effective_policy())
        return argv, env, "verify-before-ship"
    if row.package.runtime:  # the ratchets do not exercise what the app imports
        return [], {}, ""
    return [py, "-m", "fleet_ratchets.run_ratchets"], {}, "the ratchets"


def failing_stage(output: str) -> str:
    """The first line that names a failure, other than the gate's own result line; empty when none does."""
    for line in output.splitlines():
        if _STAGE_LINE.search(line) and not _RESULT_LINE.search(line):
            return line.strip()[:_STAGE_CHARS]
    return ""


def _install(row: PinnedRepo, spec: str, ctx: Context) -> str:
    """Install ``spec`` into the repo's ``.venv``; the error, or empty on success."""
    py = venv_python(row.path)
    if not py.is_file():
        return "the repo has no .venv to install into"
    code, out = run_command([str(py), "-m", "pip", "install", "--disable-pip-version-check", spec], row.path,
                     INSTALL_TIMEOUT_S, None, ctx)
    if code == 0:
        return ""
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    return lines[-1][:_STAGE_CHARS] if lines else ("timed out" if code is None else f"exit {code}")


def _origin(repo: Path) -> str:
    proc = run_git_proc(repo, ["remote", "get-url", "origin"])
    return proc.stdout.strip() if proc is not None and proc.returncode == 0 else ""


def _advance(repo: Path, base: str, ref: str) -> str:
    """Move the local base to ``ref``; empty, or the reason it did not move."""
    try:
        _git(repo, ["checkout", base], "return to the base")
        _git(repo, ["merge", "--ff-only", ref], "fast-forward the base")
    except _StepError as exc:
        return redact(exc)
    return ""


def _on_gitlab(row: PinnedRepo, ctx: Context) -> bool:
    """Whether the repo's ``origin`` is on GitLab, where a move goes through a merge request."""
    origin = _origin(row.path)
    return bool(origin) and forge.source_of(origin, ctx.gitlab_host) == forge.GITLAB


def _origin_head(repo: Path, branch: str) -> str:
    """The commit ``branch`` is on at ``origin``, read live; empty when it is not there."""
    out = _git(repo, ["ls-remote", "--heads", "origin", f"refs/heads/{branch}"], "read its origin", network=True)
    return out.split()[0] if out else ""


def _only_the_pin(row: PinnedRepo, base: str, ref: str, target: str) -> bool:
    """Whether ``ref`` is one commit past ``base`` that only moves the pin line to ``target``."""
    req = row.settings.requirements
    if _git(row.path, ["rev-list", "--count", f"{base}..{ref}"], "count its commits") != "1":
        return False
    if _git(row.path, ["diff", "--name-only", f"{ref}^", ref], "list its files") != req:
        return False
    before = _git(row.path, ["show", f"{ref}^:{req}"], "read its base")
    return repin(row.package, before, target) == _git(row.path, ["show", f"{ref}:{req}"], "read its pin")


def _recut_refusal(row: PinnedRepo, base: str, branch: str, target: str, on_origin: bool) -> str:
    """Why an earlier run's ``branch`` may not be cut again; empty when it holds just the pin.

    ``on_origin``: also as its ``origin`` holds it. Only a GitLab move pushes the branch itself, so
    anywhere else what ``origin`` has under that name does not hold the move back.
    """
    try:
        if not _only_the_pin(row, base, branch, target):
            return "it holds other work"
        there = _origin_head(row.path, branch) if on_origin else ""
        if there:
            _git(row.path, ["fetch", "origin", f"refs/heads/{branch}"], "fetch it", network=True)
            if not _only_the_pin(row, base, there, target):
                return "it holds other work on its origin"
    except (_StepError, ValueError) as exc:
        return f"what it holds could not be read ({exc})"
    return ""


def _replace_waiting(row: PinnedRepo, remote: forge.Remote, branch: str, base: str, target: str) -> None:
    """Make room on GitLab for a branch cut again: its earlier merge request is closed, never pushed over."""
    if not _origin_head(row.path, branch):
        return
    # Read again: the gate ran for a while, and someone may have pushed to it meanwhile.
    kept = _recut_refusal(row, base, branch, target, True) or drop_waiting(remote, branch)
    if kept:
        raise _StepError(f"the earlier merge request was not replaced ({kept})")


def _merge(row: PinnedRepo, branch: str, base: str, title: str, body: str, ctx: Context,
           recut_to: str = "") -> Tuple[str, str, str]:
    """Merge the passing branch into ``base``; (outcome, reason, url).

    ``recut_to`` is the target version when the branch was cut over an earlier, waiting move.
    """
    origin = _origin(row.path)
    if _on_gitlab(row, ctx):
        remote = forge.remote_of(origin)
        try:
            if recut_to:
                _replace_waiting(row, remote, branch, base, recut_to)
            _git(row.path, ["push", "origin", f"{branch}:{branch}"], "push the branch", network=True)
            pr = forge.open_and_merge(remote, branch, base, title, body, merge=True)
        except (_StepError, forge.ForgeError) as exc:
            return OPEN, f"passed, but no merge request could be opened: {exc}; branch {branch} is kept", ""
        if pr.result == forge.UNCONFIRMED:
            return UNKNOWN, f"the merge is not confirmed: {pr.note}", pr.url
        if pr.result == forge.QUEUED:
            return OPEN, "set to merge when its pipeline passes", pr.url
        if not pr.merged:
            return OPEN, pr.note or "the merge request is open", pr.url
        try:
            _git(row.path, ["fetch", "origin", base], "fetch the merge", network=True)
            lag = _advance(row.path, base, f"origin/{base}")
        except _StepError as exc:
            lag = str(exc)
        said = "merged through its merge request"
        return MERGED, said + (f"; the local {base} was not moved ({lag})" if lag else ""), pr.url
    if origin:
        try:
            _git(row.path, ["push", "origin", f"{branch}:{base}"], "push to the base", network=True)
        except _StepError as exc:
            return OPEN, f"passed, but its origin refused the merge: {exc}; branch {branch} is kept", ""
        lag = _advance(row.path, base, branch)
        return MERGED, "merged and pushed to its origin" + (f"; the local {base} was not moved ({lag})" if lag else ""), ""
    lag = _advance(row.path, base, branch)
    if lag:
        return OPEN, f"passed, but the local merge was refused ({lag}); branch {branch} is kept", ""
    return MERGED, "merged locally (the repo has no origin)", ""


def _restore(row: PinnedRepo, ctx: Context) -> str:
    """Put the ``.venv`` back to the base's pin; a note for the reason when that failed."""
    try:
        text = (row.path / row.settings.requirements).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return f"; the .venv was not put back ({exc})"
    spec = pin_spec(row.package, text)
    if not spec:
        return "; the .venv was not put back (no pin line on the base)"
    error = _install(row, spec, ctx)
    return f"; the .venv still holds the new version ({error})" if error else ""


def checkout_head(repo: Path) -> Tuple[str, str]:
    """(branch, commit) the checkout is on; empty strings when they cannot be read."""
    branch = run_git_proc(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    sha = run_git_proc(repo, ["rev-parse", "HEAD"])
    if branch is None or sha is None or branch.returncode != 0 or sha.returncode != 0:
        return "", ""
    return branch.stdout.strip(), sha.stdout.strip()


def _restart_of(row: PinnedRepo, served: str, res: Result, ctx: Context) -> None:
    """Say on a merged result how the app still running the old version can be restarted."""
    if ctx.own_root is not None and row.path.resolve() == ctx.own_root.resolve():
        res.restart = "self"
    elif (row.path / "tray.bat").is_file() and sys.platform == "win32":
        res.restart = "tray"
    else:
        res.restart = "manual"
    how = " and has no tray.bat: restart it yourself" if res.restart == "manual" else ""
    res.reason += f"; it is running ({served}) on the old version{how}"


def _retry_refusal(row: PinnedRepo, cut_at: Tuple[str, str], code: Optional[int], out: str, ctx: Context) -> str:
    """Why an unknown gate is not run again; empty when it may be. Waits for a quiet computer first."""
    if code is None and not failure.timed_out(code, out):
        return "it never started"
    ctx.say("its gate gave no result; waiting for a quiet computer to run it once more")
    loud = ctx.quiet()
    if loud:
        return loud
    if not all(cut_at) or checkout_head(row.path) != cut_at:
        return "the checkout changed"
    return preflight.busy(row.path, ctx.sessions()) or ""


def _run_gate(row: PinnedRepo, gate: Tuple[List[str], Dict[str, str], str], cut_at: Tuple[str, str], res: Result,
              ctx: Context) -> str:
    """Run the repo's gate on the branch, an unknown one twice: ``pass``, ``fail`` or ``unknown``.

    ``res`` says why for the last two.
    """
    argv, gate_env, gate_name = gate
    branch = res.branch
    log = (ctx.log_dir or journal.log_dir()) / f"{row.name}-{row.package.name}-{res.target}.log"
    logger.info("ℹ️ package sync: %s gate (%s) started", row.name, gate_name)
    code, out = run_command(argv, row.path, row.settings.gate_timeout, log, ctx, gate_env)
    again = ""
    if code is None or code == GATE_UNKNOWN_EXIT:
        refusal = _retry_refusal(row, cut_at, code, out, ctx)
        again = f"not run again: {refusal}" if refusal else "run twice"
        logger.info("ℹ️ package sync: %s gate gave no result (%s); %s", row.name,
                    failure.unknown_cause(code, out, row.settings.gate_timeout, row.path), refusal or "running it again")
        if not refusal:
            ctx.say("running its gate once more")
            log = log.with_name(f"{log.stem}-retry.log")
            code, out = run_command(argv, row.path, row.settings.gate_timeout, log, ctx, gate_env)
    if code is None or code == GATE_UNKNOWN_EXIT:
        res.outcome = UNKNOWN
        res.cause = failure.unknown_cause(code, out, row.settings.gate_timeout, row.path)
        res.next_step = failure.unknown_next_step(code, out, branch, log.name)
        res.reason = f"{gate_name} gave no result: {res.cause} ({again}); branch {branch} is kept"
        return "unknown"
    if code != 0:
        res.stage = failing_stage(out)
        res.checks = failure.failing_checks(out, row.path) or ([failure.redact(res.stage, row.path)] if res.stage else [])
        res.outcome, res.gate_failed = FAILED, True
        res.reason = f"{gate_name} failed" + (f" at: {res.stage}" if res.stage else f" (exit {code})") + \
            f"; branch {branch} is kept"
        return "fail"
    return "pass"


def _has_entry(row: PinnedRepo, target: str) -> Optional[bool]:
    """Whether release ``target`` has its changelog entry; None when the release could not be read."""
    try:
        work = Path(tempfile.mkdtemp(prefix="package-sync-release-"))
        try:
            return bump.fetch_release(row.source, target, work / "source", _RELEASES[row.package.name]) is not None
        finally:
            bump.remove_tree(work)
    except (bump.StepError, OSError, UnicodeDecodeError) as exc:
        logger.warning("⚠️ package sync: %s: the changelog of %s %s could not be read (%s)",
                       row.name, row.package.name, target, exc)
        return None


def _may_merge(row: PinnedRepo, gate: Tuple[List[str], Dict[str, str], str], cut_at: Tuple[str, str], res: Result,
               ctx: Context) -> bool:
    """Run the gate and ask the fleet's merge rule; False, with ``res`` saying why, when the branch stays."""
    branch, gate_name = res.branch, gate[2]
    result = _run_gate(row, gate, cut_at, res, ctx)
    has_entry = _has_entry(row, res.target) if result == "pass" else False
    if result == "pass" and (not all(cut_at) or checkout_head(row.path) != cut_at):
        res.outcome = UNKNOWN
        res.cause = f"the checkout changed while {gate_name} ran"
        res.reason = f"{res.cause}, so nothing was merged; branch {branch} is kept"
        res.next_step = f"look at what changed in the checkout, then run the gate on {branch} and merge it once it passes"
        return False
    if has_entry is None:
        res.outcome = UNKNOWN
        res.reason = f"passed, but the release's changelog entry could not be read; branch {branch} is kept"
        res.next_step = "check that this computer can reach the package source, then press Update again"
        return False
    merge, why = bump.merge_decision(result, has_entry)
    if not merge and result == "pass":  # any other result has already said its own reason
        res.outcome, res.reason = OPEN, f"passed, but {why}; branch {branch} is kept"
    return merge


def _level_row(row: PinnedRepo, base: str, res: Result) -> Optional[PinnedRepo]:
    """``row`` as read on a base level with ``origin``; None, with ``res`` saying why, when there is no move."""
    caught = catch_up(row, base, res.target)
    if caught.current or caught.refused:
        res.outcome, res.reason = (CURRENT, caught.current) if caught.current else (SKIPPED, caught.refused)
        return None
    row = caught.row  # read again: a fast-forwarded base may pin, and configure, differently
    res.pinned, res.kind = row.pinned, bump_kind(row.pinned, res.target)
    if row.settings.error:
        res.outcome, res.reason = SKIPPED, row.settings.error
        return None
    return row


def move(row: PinnedRepo, target: str, versions: Sequence[str], ctx: Context) -> Result:
    """Move ``row`` to ``target``; every outcome is a :class:`Result`, never an exception."""
    res = Result(row.id, row.name, row.package.name, row.pinned, target, UNKNOWN)
    if row.pinned == target:
        res.outcome, res.reason = CURRENT, f"already on {target}"
        return res
    if target not in versions:
        res.outcome, res.reason = FAILED, f"version {target} was not found at the package source"
        return res
    res.kind = bump_kind(row.pinned, target)
    if row.settings.error:
        res.outcome, res.reason = SKIPPED, row.settings.error
        return res
    sessions = ctx.sessions()
    verdict = preflight.check(row.path, row.settings.base, sessions, ctx.processes, runtime=row.package.runtime)
    if verdict.skip:
        res.outcome, res.reason = SKIPPED, verdict.skip
        return res
    base = base_of(row)
    level = _level_row(row, base, res)
    if level is None:
        return res
    row = level
    refused = index_pin.refusal(row, lambda cmd, timeout: run_command(cmd, row.path, timeout, None, ctx)) \
        if is_index_spec(row.spec) else None
    if refused:
        res.outcome, res.reason = (FAILED if refused[0] else SKIPPED), refused[1]
        return res
    argv, gate_env, gate_name = gate_argv(row)
    if not argv:
        res.outcome = SKIPPED
        res.reason = f"no test covers it: set a gate in its [{row.package.table}] settings"
        return res
    branch = f"{BRANCH_PREFIX}{row.package.name}-v{target}"
    res.branch = branch
    exists = run_git_proc(row.path, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])
    if exists is None:
        res.outcome, res.reason = SKIPPED, "its branches could not be read"
        return res
    recut = exists.returncode == 0
    if recut:
        refusal = _recut_refusal(row, base, branch, target, _on_gitlab(row, ctx))
        if refusal:
            res.outcome, res.reason = SKIPPED, f"branch {branch} is left alone: {refusal}"
            return res
    cut = committed = installed = False
    try:
        ctx.say("cutting the branch")
        _git(row.path, ["checkout", "-B" if recut else "-b", branch], "cut the branch")
        cut = True
        req = row.path / row.settings.requirements
        text = req.read_text(encoding="utf-8")
        # runtime-write-exempt: the move edits the pin line in the target repo's own checkout, its whole purpose
        req.write_text(repin(row.package, text, target), encoding="utf-8", newline="")
        _git(row.path, ["add", "--", row.settings.requirements], "stage the pin")
        title = f"chore: move {row.package.name} to {target}"
        _git(row.path, ["commit", "-m", title, "-m", f"From {row.pinned}, a {res.kind} move, by package sync."],
             "commit the pin")
        committed = True
        cut_at = checkout_head(row.path)
        spec = pin_spec(row.package, req.read_text(encoding="utf-8")) or ""
        installed = True
        ctx.say(f"installing {row.package.name} {target}")
        error = _install(row, spec, ctx)
        if error:
            res.outcome, res.reason = FAILED, f"the install failed: {error}; branch {branch} is kept"
            res.checks = [failure.redact(f"install failed: {error}", row.path)]
            return res
        ctx.say(f"running its gate ({gate_name})")
        if not _may_merge(row, (argv, gate_env, gate_name), cut_at, res, ctx):
            return res
        body = (f"Moves {row.package.name} from {row.pinned} to {target} (a {res.kind} move). "
                f"The repo's gate ({gate_name}) passed on this branch. Opened by package sync.")
        mid_turn = preflight.busy(row.path, ctx.sessions())
        if mid_turn:
            res.outcome, res.reason = OPEN, f"passed, but {mid_turn}; branch {branch} is kept"
        else:
            ctx.say("merging")
            res.outcome, res.reason, res.url = _merge(row, branch, base, title, body, ctx, target if recut else "")
            if res.outcome == UNKNOWN:
                res.next_step = "open its merge request on GitLab and check whether it merged"
            # A base that was not moved has no new code to restart onto.
            if res.outcome == MERGED and verdict.served and checkout_head(row.path)[0] == base \
                    and pin_spec(row.package, req.read_text(encoding="utf-8")) == spec:
                _restart_of(row, verdict.served, res, ctx)
        return res
    except (_StepError, OSError, UnicodeDecodeError, ValueError) as exc:
        res.outcome, res.reason = FAILED, f"{exc}; " + (f"branch {branch} is kept" if committed else "nothing was changed")
        if not committed:
            res.branch = ""  # no branch holds anything to repair
        return res
    finally:
        empty = cut and not committed  # this move's own branch, holding nothing
        if empty:
            _undo_pin(row, res)
        _finish(row, base, branch, res, empty, installed, ctx)


def _undo_pin(row: PinnedRepo, res: Result) -> None:
    """Put back a pin line that was never committed; left in place it would follow the checkout to the base."""
    # checkout, not restore: restore needs git 2.23.
    proc = run_git_proc(row.path, ["checkout", "HEAD", "--", row.settings.requirements], timeout=GIT_TIMEOUT_S)
    if proc is None or proc.returncode != 0:
        res.reason += f"; {row.settings.requirements} could not be put back, so it still holds the new pin"


def _finish(row: PinnedRepo, base: str, branch: str, res: Result, empty: bool, installed: bool, ctx: Context) -> None:
    """End on the base branch; drop a merged or empty branch; put back a ``.venv`` left on the new version."""
    on = checkout_head(row.path)[0]
    if on and on not in (base, branch):  # someone else switched it: leave their checkout alone
        res.reason += f"; the checkout was switched to {on} during the run and was left there, so its .venv may hold the new version"
        return
    proc = run_git_proc(row.path, ["checkout", base], timeout=GIT_TIMEOUT_S)
    if proc is None or proc.returncode != 0:
        res.reason += f"; the checkout could not return to {base}, so it is still on {branch}"
        if res.outcome == MERGED:
            res.outcome = UNKNOWN
            res.next_step = f"check out {base} in that repo; the move itself is merged"
        return
    if res.outcome == MERGED or empty:
        run_git_proc(row.path, ["branch", "-D", branch], timeout=GIT_TIMEOUT_S)
        if empty:
            res.branch = ""
    if res.outcome != MERGED and installed:
        ctx.say("putting its .venv back")
        res.reason += _restore(row, ctx)
    logger.info("ℹ️ package sync: %s %s %s -> %s: %s (%s)", row.name, row.package.name, row.pinned, res.target,
                res.outcome, res.reason)
