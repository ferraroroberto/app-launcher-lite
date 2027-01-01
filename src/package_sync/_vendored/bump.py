"""The shared-package update bot: open a bump pull request when a newer release is tagged.

It serves both packages of project-scaffolding, `fleet-ratchets` (`[ratchets_update]`, described below) and
`fleet-helpers` (`[helpers_update]`, the same keys; its `gate` is required, since only the app's own tests
exercise a helper). A repo with no `[helpers_update]` table is not checked for that package.

Run from a repo that pins the package (or name it with `--repo`, repeatable). For each repo it reads the
`[ratchets_update]` table of `.fleet.toml`, finds the pin line in the requirements file and lists the
release tags of the source over plain git (`git ls-remote`, so any host works and no forge account is
needed to read). When a newer `ratchets-v<X.Y.Z>` exists it:

1. checks out the tagged source into a temporary folder and reads that release's changelog entry;
2. cuts `ratchets-bump/v<X.Y.Z>` in a temporary worktree off the remote's base branch and edits the pin;
3. installs the tagged package into a temporary `site-packages` folder put first on `PYTHONPATH`, so the
   repo's own `.venv` runs the gate against the new release without being changed;
4. runs the gate (exit 0 pass, 3 or a timeout unknown, anything else fail), pushes the branch and opens
   the pull request (GitHub through `gh`, GitLab through `glab`, `none` pushes the branch only);
5. merges it when `merge_decision` says so: the gate passed and the changelog has its entry, whatever the
   kind of release. A merge counts only once the forge
   reports it merged.

A bump branch already on the remote means a pull request is open or was handled: the bot reports it
and does nothing more, so a daily job never opens a second one. A bump pull request the repo's pin has
already reached is closed. Each repo runs on its own: whatever goes wrong in one is that repo's outcome and
the next one still runs. Every repo gets a `BUMP=` line as it ends and a line of the closing report. Exit,
after every repo was tried: 0 nothing to do, or a pull request left as the rules say; 1 the gate failed or a
step failed; 2 bad configuration; 3 a result could not be established (gate unknown, merge or close not confirmed,
a call that timed out).

Standard library only. Reference: docs/ratchets/general/ratchets-package.md ("Update bot") in project-scaffolding.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

SOURCE = "https://github.com/ferraroroberto/project-scaffolding"
#: A full ratchet run on the largest pilot takes minutes; past half an hour the gate is reported unknown.
DEFAULT_GATE_TIMEOUT_S = 1800
#: Network git and forge calls; a hung one is reported as a failed step, never waited on forever.
CALL_TIMEOUT_S = 300
#: Gate output lines echoed to the bot's own log (never to the pull request: it is public text).
GATE_TAIL_LINES = 40
KINDS = ("patch", "minor", "major")
FORGES = ("github", "gitlab", "none")
EXIT_RANK = {0: 0, 3: 1, 1: 2, 2: 3}

# no-window-exempt: ships in the fleet-ratchets wheel, which cannot import this repo's src/
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_HEADING = re.compile(r"^## (\d+\.\d+\.\d+) \((major|minor|patch)\)\s*$", re.MULTILINE)


class StepError(RuntimeError):
    """A git, pip or forge step failed; the message names the step and its exit."""


class StepTimeout(StepError):
    """A step did not answer in time, so whether it took effect is unknown."""


@dataclass(frozen=True)
class Package:
    name: str  # the distribution name in the pin line
    slug: str  # names its tags, bump branches and tables: ratchets | helpers
    folder: str  # where its pyproject.toml sits in the source repo
    default_gate: tuple[str, ...]  # empty: the repo must name one
    changelog_path: str  # in the release repo, read at the new tag

    @property
    def tag_prefix(self) -> str:
        return f"{self.slug}-v"

    @property
    def branch_prefix(self) -> str:
        return f"{self.slug}-bump/v"

    @property
    def changelog(self) -> str:
        return self.changelog_path

    @property
    def table(self) -> str:
        return f"{self.slug}_update"

    @property
    def module(self) -> str:
        return self.name.replace("-", "_")

    @property
    def pin(self) -> re.Pattern[str]:
        name = self.name.replace("-", "[-_]")
        return re.compile(rf"^\s*{name}\s*@\s*\S*{re.escape(self.tag_prefix)}(\d+\.\d+\.\d+)", re.MULTILINE)


RATCHETS = Package("fleet-ratchets", "ratchets", ".", ("{python}", "-m", "fleet_ratchets.run_ratchets"),
                   "docs/ratchets/general/ratchets-changelog.md")
HELPERS = Package("fleet-helpers", "helpers", "config/helpers_package", (), "docs/shared-code/helpers-changelog.md")
PACKAGES = (RATCHETS, HELPERS)


@dataclass(frozen=True)
class Config:
    enabled: bool
    forge: str
    remote: str
    base: str
    requirements: str
    gate: tuple[str, ...]
    gate_timeout: int
    source: str
    package: Package = RATCHETS


@dataclass(frozen=True)
class Outcome:
    state: str  # disabled | none | exists | opened | pushed | merged | failed | unknown | error
    exit: int
    detail: str
    old: str = ""  # the version the repo pins, and the one the bump moves it to
    new: str = ""


@dataclass(frozen=True)
class StalePr:
    """A bump pull request the repo's pin has already reached."""

    number: int
    branch: str


def version(text: str) -> tuple[int, int, int]:
    m = _VERSION.fullmatch(text)
    if not m:
        raise ValueError(f"not a version: {text!r}")
    return int(m[1]), int(m[2]), int(m[3])


def bump_kind(old: str, new: str) -> str:
    a, b = version(old), version(new)
    return "major" if b[0] != a[0] else "minor" if b[1] != a[1] else "patch"


def stricter(a: str, b: str) -> str:
    return max(a, b, key=KINDS.index)


def load_config(root: Path, source: str | None, package: Package = RATCHETS) -> Config:
    """The repo's update table for the package; ValueError on a bad value. A missing table is disabled."""
    path = root / ".fleet.toml"
    table = tomllib.loads(path.read_text(encoding="utf-8")).get(package.table, {}) if path.is_file() else {}
    forge = table.get("forge", "github")
    if forge not in FORGES:
        raise ValueError(f"[{package.table}] forge must be one of {', '.join(FORGES)}")
    gate = table.get("gate", list(package.default_gate))
    if not gate and not table.get("enabled", False):
        gate = ["{python}"]  # a repo not on the bot is reported disabled, not misconfigured
    if not isinstance(gate, list) or not gate or not all(isinstance(g, str) for g in gate):
        raise ValueError(f"[{package.table}] gate must be a non-empty list of strings")
    if not isinstance(table.get("enabled", False), bool):
        raise ValueError(f"[{package.table}] enabled must be true or false")
    return Config(
        enabled=table.get("enabled", False),
        forge=forge,
        remote=str(table.get("remote", "origin")),
        base=str(table.get("base", "main")),
        requirements=str(table.get("requirements", "requirements.txt")),
        gate=tuple(gate),
        gate_timeout=int(table.get("gate_timeout", DEFAULT_GATE_TIMEOUT_S)),
        source=source or str(table.get("source", SOURCE)),
        package=package,
    )


def pinned(requirements: str, package: Package = RATCHETS) -> str:
    """The version the requirements text pins; ValueError when the package has no pin line."""
    m = package.pin.search(requirements)
    if not m:
        raise ValueError(f"no `{package.name} @ ...{package.tag_prefix}<version>...` pin line")
    return m[1]


def repin(requirements: str, old: str, new: str, package: Package = RATCHETS) -> str:
    """The requirements text with the pin line moved from `old` to `new` (tag and wheel name alike)."""
    m = package.pin.search(requirements)
    if not m:
        raise ValueError("no pin line to move")
    start = requirements.rfind("\n", 0, m.start(1)) + 1
    end = requirements.find("\n", m.end(1))
    end = len(requirements) if end == -1 else end
    line = requirements[start:end]
    prefix, wheel = package.tag_prefix, package.module
    moved = line.replace(f"{prefix}{old}", f"{prefix}{new}").replace(f"{wheel}-{old}-", f"{wheel}-{new}-")
    return requirements[:start] + moved + requirements[end:]


def changelog_entry(text: str, ver: str) -> tuple[str, str] | None:
    """(kind, body) of the `## <ver> (<kind>)` entry, or None when the release has none."""
    for h in _HEADING.finditer(text):
        if h[1] == ver:
            nxt = text.find("\n## ", h.end())
            body = text[h.end(): len(text) if nxt == -1 else nxt].strip()
            return h[2], body
    return None


def changelog_link(source: str, ver: str, kind: str, package: Package = RATCHETS) -> str:
    """Where a reviewer reads the entry: a GitHub anchor when the source is on GitHub, else the file at the tag.

    A source that is not a URL is a folder on this machine, and a pull request is public text: it is never named.
    """
    tag = f"{package.tag_prefix}{ver}"
    if source.startswith("https://github.com/"):
        anchor = re.sub(r"[^a-z0-9 -]", "", f"{ver} ({kind})".lower()).replace(" ", "-")
        return f"{source.removesuffix('.git')}/blob/{tag}/{package.changelog}#{anchor}"
    where = source if re.match(r"^https?://", source) else "a local release source"
    return f"{package.changelog} at tag {tag} of {where}"


def merge_decision(gate: str, has_entry: bool) -> tuple[bool, str]:
    """Whether a package move may merge itself, and why (or why not): the one rule of the fleet.

    Every tool that moves a pin calls this rather than deciding for itself. `gate` is pass, fail or unknown, and only a pass
    merges; `has_entry` says whether the release has its changelog entry. The kind of release plays no part.
    """
    if gate != "pass":
        return False, f"the gate result is {gate}"
    if not has_entry:
        return False, "the release has no changelog entry"
    return True, "the gate passed"


def run(cmd: list[str], cwd: Path | None = None, *, timeout: int = CALL_TIMEOUT_S,
        env: dict[str, str] | None = None, step: str = "") -> str:
    """Run a command; its stdout, or StepError naming the step, the exit and the last error line."""
    try:
        res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, env=env, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW, check=False)
    except subprocess.TimeoutExpired as exc:
        raise StepTimeout(f"{step or cmd[0]}: no answer in {timeout} s") from exc
    except OSError as exc:
        raise StepError(f"{step or cmd[0]}: {type(exc).__name__}: {exc}") from exc
    if res.returncode != 0:
        last = (res.stderr.strip() or res.stdout.strip()).splitlines()[-1:] or [""]
        raise StepError(f"{step or cmd[0]}: exit {res.returncode}: {last[0]}")
    return res.stdout


def released(source: str, package: Package = RATCHETS) -> list[str]:
    """Every `<tag prefix>X.Y.Z` release version on the source, oldest first; other tags are ignored."""
    out = run(["git", "ls-remote", "--tags", "--refs", source, f"refs/tags/{package.tag_prefix}*"], step="list release tags")
    found = []
    for line in out.splitlines():
        tag = line.rpartition("refs/tags/")[2]
        ver = tag.removeprefix(package.tag_prefix)
        if tag != ver and _VERSION.fullmatch(ver):
            found.append(ver)
    return sorted(set(found), key=version)


def remote_slug(url: str) -> tuple[str, str]:
    """(host, owner/name) of a forge remote URL, https or scp-style."""
    m = re.match(r"^(?:https?://(?:[^@/]+@)?([^/]+)/|(?:ssh://)?[^@]+@([^:/]+)[:/])(.+?)(?:\.git)?/?$", url)
    if not m:
        raise StepError(f"cannot read a forge project from the remote URL {url!r}")
    return m[1] or m[2], m[3]


def forge_open(cfg: Config, root: Path, branch: str, title: str, body: str) -> str:
    """Open the pull (merge) request; its URL."""
    host, slug = remote_slug(run(["git", "remote", "get-url", cfg.remote], root, step="read remote").strip())
    if cfg.forge == "github":
        return run(["gh", "pr", "create", "--repo", slug, "--head", branch, "--base", cfg.base,
                    "--title", title, "--body", body], root, step="gh pr create").strip()
    env = {**os.environ, "GITLAB_HOST": host}
    out = run(["glab", "mr", "create", "-R", slug, "--source-branch", branch, "--target-branch", cfg.base,
               "--title", title, "--description", body, "--yes", "--no-editor"], root, env=env, step="glab mr create")
    urls = re.findall(r"https?://\S+", out)
    return urls[-1] if urls else out.strip()


def forge_merge(cfg: Config, root: Path, branch: str) -> bool:
    """Squash-merge the request; True only once the forge reports it merged."""
    host, slug = remote_slug(run(["git", "remote", "get-url", cfg.remote], root, step="read remote").strip())
    if cfg.forge == "github":
        run(["gh", "pr", "merge", branch, "--repo", slug, "--squash", "--delete-branch"], root, step="gh pr merge")
        state = run(["gh", "pr", "view", branch, "--repo", slug, "--json", "state", "-q", ".state"], root, step="gh pr view")
        return state.strip() == "MERGED"
    env = {**os.environ, "GITLAB_HOST": host}
    run(["glab", "mr", "merge", branch, "-R", slug, "--squash", "--remove-source-branch", "--yes"], root, env=env,
        step="glab mr merge")
    view = run(["glab", "mr", "view", branch, "-R", slug, "--output", "json"], root, env=env, step="glab mr view")
    return re.search(r'"state"\s*:\s*"merged"', view) is not None


def open_bumps(cfg: Config, root: Path) -> list[StalePr]:
    """The open bump requests from the bot's own branches of this repo, aimed at its base; none without a forge."""
    if cfg.forge == "none":
        return []
    host, slug = remote_slug(run(["git", "remote", "get-url", cfg.remote], root, step="read remote").strip())
    prefix = cfg.package.branch_prefix
    if cfg.forge == "github":
        rows = json.loads(run(["gh", "pr", "list", "--repo", slug, "--state", "open", "--base", cfg.base, "--limit", "200",
                               "--json", "number,headRefName,isCrossRepository"], root, step="gh pr list"))
        found = [(row["number"], row["headRefName"]) for row in rows if not row["isCrossRepository"]]
    else:
        env = {**os.environ, "GITLAB_HOST": host}
        rows = json.loads(run(["glab", "mr", "list", "-R", slug, "--target-branch", cfg.base, "--per-page", "100",
                               "--output", "json"], root, env=env, step="glab mr list"))
        found = [(row["iid"], row["source_branch"]) for row in rows if row["source_project_id"] == row["target_project_id"]]
    return [StalePr(number, branch) for number, branch in found
            if branch.startswith(prefix) and _VERSION.fullmatch(branch.removeprefix(prefix))]


def forge_close(cfg: Config, root: Path, stale: StalePr, pin: str) -> bool:
    """Close the request with a note and drop its branch; True only once the forge reports it closed."""
    host, slug = remote_slug(run(["git", "remote", "get-url", cfg.remote], root, step="read remote").strip())
    number, note = str(stale.number), f"Superseded: {cfg.base} already pins {pin}."
    if cfg.forge == "github":
        run(["gh", "pr", "close", number, "--repo", slug, "--comment", note], root, step="gh pr close")
        view = run(["gh", "pr", "view", number, "--repo", slug, "--json", "state"], root, step="gh pr view")
    else:
        env = {**os.environ, "GITLAB_HOST": host}
        run(["glab", "mr", "note", number, "-R", slug, "--message", note], root, env=env, step="glab mr note")
        run(["glab", "mr", "close", number, "-R", slug], root, env=env, step="glab mr close")
        view = run(["glab", "mr", "view", number, "-R", slug, "--output", "json"], root, env=env, step="glab mr view")
    if json.loads(view)["state"].lower() != "closed":
        return False
    try:
        run(["git", "push", "-q", cfg.remote, "--delete", stale.branch], root, step="delete stale branch")
    except StepError as exc:
        print(f"  cleanup| {exc}", flush=True)
    return True


def close_stale(cfg: Config, root: Path, pin: str) -> tuple[str, int]:
    """Close every bump request `pin` has reached; (what to report, exit). A failure never stops the bump."""
    try:
        stale = [pr for pr in open_bumps(cfg, root)
                 if version(pr.branch.removeprefix(cfg.package.branch_prefix)) <= version(pin)]
    except (StepError, ValueError, KeyError, TypeError) as exc:
        return f" stale=unknown ({exc})", 3
    said, worst = "", 0
    for pr in stale:
        try:
            closed, why = forge_close(cfg, root, pr, pin), "the forge did not report it closed"
        except (StepError, ValueError, KeyError, TypeError) as exc:
            closed, why = False, str(exc)
        said += f" stale=#{pr.number} closed" if closed else f" stale=#{pr.number} unknown ({why})"
        worst = worst if closed else 3
    return said, worst


def venv_python(root: Path) -> Path:
    return root / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def install_release(src: Path, overlay: Path, package: Package = RATCHETS) -> None:
    """Build and install the tagged source into `overlay`, which the gate puts first on `PYTHONPATH`.

    The folder is named `site-packages` so the package's `installed()` check treats it as an install,
    not a vendored copy, and resolves the repo from the working folder.
    """
    run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-deps",
         "--target", str(overlay), str(src / package.folder)], timeout=CALL_TIMEOUT_S, step="install release")


def run_gate(cfg: Config, root: Path, tree: Path, overlay: Path) -> tuple[str, str]:
    """(pass | fail | unknown, detail) of the configured gate, run in `tree` against the overlay package."""
    python = venv_python(root)
    if not python.is_file():
        return "unknown", "the repo has no .venv to run the gate in"
    cmd = [part.replace("{python}", str(python)) for part in cfg.gate]
    env = {**os.environ, "PYTHONUTF8": "1",
           "PYTHONPATH": os.pathsep.join(p for p in (str(overlay), os.environ.get("PYTHONPATH", "")) if p),
           "PATH": os.pathsep.join((str(python.parent), os.environ.get("PATH", "")))}
    try:
        res = subprocess.run(cmd, cwd=tree, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=cfg.gate_timeout, env=env, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW,
                             check=False)
    except subprocess.TimeoutExpired:
        return "unknown", f"the gate passed its {cfg.gate_timeout} s timeout"
    except OSError as exc:
        return "unknown", f"the gate could not start: {exc}"
    for line in (res.stdout + res.stderr).splitlines()[-GATE_TAIL_LINES:]:
        print(f"  gate| {line}")
    state = "pass" if res.returncode == 0 else "unknown" if res.returncode == 3 else "fail"
    return state, f"exit {res.returncode}"


def body_text(cfg: Config, old: str, new: str, kind: str, entry: tuple[str, str] | None, gate: tuple[str, str],
              decision: tuple[bool, str]) -> str:
    link = changelog_link(cfg.source, new, entry[0] if entry else kind, cfg.package)
    reason = entry[1] if entry else "_The release has no changelog entry: read the tag before merging._"
    merge = "merges itself" if decision[0] else "left open for a person"
    return (f"Moves the `{cfg.package.name}` pin from {old} to {new}: a **{kind}** release.\n\n"
            f"**Why this release:** {link}\n\n{reason}\n\n"
            f"**Gate:** {gate[0]} ({gate[1]}), the repo's `[{cfg.package.table}]` gate run against the new release.\n\n"
            f"**Merge:** {merge}: {decision[1]}.\n\nOpened by the {cfg.package.name} update bot.")


def fetch_release(source: str, ver: str, dest: Path, package: Package = RATCHETS) -> tuple[str, str] | None:
    """Check the tagged source out into `dest` (a new folder); its changelog entry, None when it has none."""
    tag = f"{package.tag_prefix}{ver}"
    run(["git", "init", "-q", str(dest)], step="init source")
    run(["git", "fetch", "-q", "--depth", "1", source, f"refs/tags/{tag}:refs/tags/{tag}"], dest,
        step="fetch release tag")
    run(["git", "checkout", "-q", tag], dest, step="check out release tag")
    log = dest / package.changelog
    return changelog_entry(log.read_text(encoding="utf-8"), ver) if log.is_file() else None


def bump(root: Path, cfg: Config, head: str, old: str, new: str, work: Path) -> Outcome:
    """Do one bump in `work` (a scratch folder the caller removes); the outcome for the `BUMP=` line."""
    kind, package = bump_kind(old, new), cfg.package
    branch = f"{package.branch_prefix}{new}"
    src = work / "source"
    entry = fetch_release(cfg.source, new, src, package)
    if entry:
        kind = stricter(kind, entry[0])

    tree = work / "tree"
    run(["git", "worktree", "add", "-q", "-b", branch, str(tree), head], root, step="add worktree")
    try:
        req = tree / cfg.requirements
        moved = repin(req.read_text(encoding="utf-8"), old, new, package)
        req.write_text(moved, encoding="utf-8", newline="\n")  # runtime-write-exempt: the pin, in the bot's temp worktree
        run(["git", "add", cfg.requirements], tree, step="stage pin")
        run(["git", "commit", "-q", "-m", f"chore: bump {package.name} to {new}", "-m",
             f"A {kind} release; its changelog entry gives the reason."], tree, step="commit pin")

        overlay = work / "overlay" / "site-packages"
        try:
            install_release(src, overlay, package)
            gate = run_gate(cfg, root, tree, overlay)
        except StepError as exc:
            gate = ("unknown", f"the release did not install: {exc}")
        decision = merge_decision(gate[0], entry is not None)

        run(["git", "push", "-q", cfg.remote, f"{branch}:{branch}"], tree, step="push bump branch")
        summary = f"version={new} kind={kind} gate={gate[0]} ({gate[1]})"
        if cfg.forge == "none":
            return Outcome("pushed", _gate_exit(gate[0]), f"{summary} merged=no reason=no forge to merge through")
        url = forge_open(cfg, root, branch, f"chore: bump {package.name} to {new}",
                         body_text(cfg, old, new, kind, entry, gate, decision))
        if not decision[0]:
            return Outcome("opened", _gate_exit(gate[0]), f"{summary} merged=no reason={decision[1]} url={url}")
        if forge_merge(cfg, root, branch):
            return Outcome("merged", 0, f"{summary} merged=yes url={url}")
        return Outcome("opened", 3, f"{summary} merged=unknown reason=the forge did not report it merged url={url}")
    finally:
        for cleanup in (["git", "worktree", "remove", "--force", str(tree)], ["git", "branch", "-D", branch]):
            try:
                run(cleanup, root, step="clean up")
            except StepError as exc:
                print(f"  cleanup| {exc}", flush=True)


def remove_tree(path: Path) -> None:
    """Delete the scratch folder; git writes its objects read-only, which a plain rmtree leaves behind on Windows."""
    try:
        for item in path.rglob("*"):
            if item.is_file() and not item.is_symlink():
                os.chmod(item, stat.S_IWRITE | stat.S_IREAD)
        shutil.rmtree(path)
    except OSError as exc:
        print(f"  cleanup| could not remove the scratch folder: {exc}", flush=True)


def _gate_exit(gate: str) -> int:
    return {"pass": 0, "fail": 1}.get(gate, 3)


def check_repo(root: Path, source: str | None, package: Package = RATCHETS) -> Outcome:
    """One repo end to end: config, pin, newest release, then a bump when one is due."""
    try:
        cfg = load_config(root, source, package)
    except (ValueError, OSError) as exc:  # a TOML or an encoding error is a ValueError
        return Outcome("error", 2, str(exc))
    if not cfg.enabled:
        return Outcome("disabled", 0, f"[{package.table}] enabled is not true")
    try:
        # The pin the pull request changes is the remote base's, which a local checkout may lag.
        run(["git", "fetch", "-q", cfg.remote, cfg.base], root, step="fetch base branch")
        head = run(["git", "rev-parse", "FETCH_HEAD"], root, step="read base").strip()
        text = run(["git", "show", f"{head}:{cfg.requirements}"], root, step=f"read {cfg.requirements} on {cfg.base}")
        try:
            old = pinned(text, package)
        except ValueError as exc:
            return Outcome("error", 2, f"{cfg.requirements}: {exc}")
    except StepError as exc:
        return _stopped(exc)
    said, stale_exit = close_stale(cfg, root, old)
    outcome = _bump_if_due(root, cfg, head, old)
    return replace(outcome, detail=outcome.detail + said, exit=max(outcome.exit, stale_exit, key=EXIT_RANK.__getitem__),
                   old=old)


def _stopped(exc: StepError) -> Outcome:
    return Outcome("unknown", 3, str(exc)) if isinstance(exc, StepTimeout) else Outcome("failed", 1, str(exc))


def _bump_if_due(root: Path, cfg: Config, head: str, old: str) -> Outcome:
    """Move the pin from `old` to the newest release when there is one the bot has not handled."""
    package, newest = cfg.package, ""
    try:
        newest = (released(cfg.source, package) or [old])[-1]
        if version(newest) <= version(old):
            return Outcome("none", 0, f"pinned={old} newest={newest}", new=old)
        branch = f"{package.branch_prefix}{newest}"
        if run(["git", "ls-remote", "--heads", cfg.remote, branch], root, step="look for bump branch").strip():
            return Outcome("exists", 0, f"version={newest} branch={branch} is already on {cfg.remote}", new=newest)
        work = Path(tempfile.mkdtemp(prefix=f"{package.slug}-bump-"))
        try:
            return replace(bump(root, cfg, head, old, newest, work), new=newest)
        finally:
            remove_tree(work)
    except StepError as exc:
        return replace(_stopped(exc), new=newest)
    except Exception as exc:  # noqa: BLE001 -- the pin and the target are known here, so the report can name them
        return Outcome("failed", 1, f"{type(exc).__name__}: {exc}", new=newest)


def warn_retired(root: Path) -> None:
    """Say once that a leftover `auto_merge` key does nothing."""
    path = root / ".fleet.toml"
    try:
        tables = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (ValueError, OSError):
        return  # check_repo reports a file that cannot be read
    named = [f"[{p.table}]" for p in PACKAGES if "auto_merge" in tables.get(p.table, {})]
    if named:
        print(f"WARN repo={root.name} auto_merge in {', '.join(named)} is retired and ignored: remove it", flush=True)


def check_alone(root: Path, source: str | None, package: Package) -> Outcome:
    """`check_repo`, with anything it raises turned into this repo's outcome so the next repo still runs."""
    try:
        return check_repo(root, source, package)
    except Exception as exc:  # noqa: BLE001 -- one repo must never stop the run
        return Outcome("failed", 1, f"{type(exc).__name__}: {exc}")


def report(rows: list[tuple[str, str, Outcome]]) -> str:
    """The closing report: one line per repo and package."""
    lines = [f"REPORT {len(rows)} result(s): repo | package | from -> to | outcome | reason"]
    for repo, package, out in rows:
        lines.append(f"  {repo} | {package} | {out.old or '?'} -> {out.new or '?'} | {out.state} | {out.detail}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", action="append", type=Path, help="a repo to check (repeatable); default the working folder")
    ap.add_argument("--source", help=f"where releases are tagged (a URL or a local repo); default {SOURCE}")
    args = ap.parse_args(argv)
    # A scheduled job's pipe is cp1252 on Windows, and one gate line it cannot encode would end the whole run.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]  # TextIOWrapper
    worst, rows = 0, []
    for given in args.repo or [Path.cwd()]:
        root = given.resolve()
        warn_retired(root)
        for package in PACKAGES:
            outcome = check_alone(root, args.source, package)
            if package is not RATCHETS and outcome.state == "disabled":
                continue  # a repo that never adopted the package has nothing to report
            print(f"BUMP={outcome.state} repo={root.name} package={package.name} {outcome.detail}", flush=True)
            rows.append((root.name, package.name, outcome))
            worst = max(worst, outcome.exit, key=EXIT_RANK.__getitem__)
    print(report(rows), flush=True)
    return worst


if __name__ == "__main__":
    sys.exit(main())
