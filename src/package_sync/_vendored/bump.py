"""The shared-package update bot: open a bump pull request when a newer release is tagged.

It serves both packages of project-scaffolding, `fleet-ratchets` (`[ratchets_update]`, described below) and
`fleet-helpers` (`[helpers_update]`, the same keys; its `gate` is required, since only the app's own tests
exercise a helper). A repo with no `[helpers_update]` table is not checked for that package.

Run from a repo that pins the package (or name it with `--repo`, repeatable). For each repo it reads the
`[ratchets_update]` table of `.fleet.toml`, finds the pin line in the requirements file and lists the
release tags of the source (`with_source` says which) over plain git (`git ls-remote`, so any host works and no forge account is
needed to read). When a newer `ratchets-v<X.Y.Z>` exists it:

1. checks out the tagged source into a temporary folder and reads that release's changelog entry;
2. cuts `ratchets-bump/v<X.Y.Z>` in a temporary worktree off the remote's base branch and edits the pin;
3. installs the tagged package into a temporary `site-packages` folder put first on `PYTHONPATH`, so the
   repo's own `.venv` runs the gate against the new release without being changed;
4. runs the gate (exit 0 pass, 3 or a timeout unknown, anything else fail), pushes the branch and opens
   the pull request (GitHub through `gh`, GitLab through `glab`, any other host gets the branch only);
5. merges it when `merge_decision` says so: the gate passed and the changelog has its entry, whatever the
   kind of release. A merge counts only once the forge
   reports it merged.

A bump branch already on the remote means a pull request is open or was handled: the bot reports it
and does nothing more, so a daily job never opens a second one. A repo that commits the release wheel and pins
it as `file:<path>` gets the new release wheel in that folder, built from the tag and checked against the digest the
tag records, in the same commit as the pin; the old wheel is deleted. For a pin of the form `<package>==<X.Y.Z>` the
wheel the machine's package index serves is checked against that digest, which `.fleet.toml` then records. A bump pull request the repo's pin has
already reached is closed. Each repo runs on its own: whatever goes wrong in one is that repo's outcome and
the next one still runs. Every repo gets a `BUMP=` line as it ends and a line of the closing report, and a
`HELD=` line names each bump whose gate did not pass. The exit says whether the bot itself worked, after every
repo was tried: 0 nothing to do, or a pull request left as the rules say, a held one included; 1 a step failed;
2 bad configuration; 3 a result could not be established (merge or close not confirmed, a call that timed out).

After the bumps it judges every base branch a recent bump landed on (`post_merge.py`): a base newly red exits 1, a
check newly not established exits 3, and the closing line names each bump. A release recorded there as having broken
a repo is not bumped to again (`BUMP=held`).

Standard library only. Reference: docs/ratchets/general/ratchets-package.md ("Update bot") in project-scaffolding.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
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
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING or __package__:
    from . import forge as _forge
    from . import release_files as _files
    from .forge import CALL_TIMEOUT_S, FORGES, Unconfirmed, remote_slug
    from .forge import NO_WINDOW as _NO_WINDOW
    from .forge import StepError as StepError  # other tools take these three from here
    from .forge import StepTimeout as StepTimeout
    from .forge import run as run
else:
    import forge as _forge
    import release_files as _files
    from forge import CALL_TIMEOUT_S, FORGES, Unconfirmed, remote_slug
    from forge import NO_WINDOW as _NO_WINDOW
    from forge import StepError as StepError
    from forge import StepTimeout as StepTimeout
    from forge import run as run


#: A full ratchet run on the largest pilot takes minutes; past half an hour the gate is reported unknown.
DEFAULT_GATE_TIMEOUT_S = 1800
#: Gate output lines echoed to the bot's own log (never to the pull request: it is public text).
GATE_TAIL_LINES = 40
KINDS = ("patch", "minor", "major")
EXIT_RANK = {0: 0, 3: 1, 1: 2, 2: 3}

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_HEADING = re.compile(r"^## (\d+\.\d+\.\d+) \((major|minor|patch)\)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Package:
    name: str  # the distribution name in the pin line
    slug: str  # names its tags, bump branches and tables: ratchets | helpers
    folder: str  # where its pyproject.toml sits in the source repo
    default_gate: tuple[str, ...]  # empty: the repo must name one
    changelog_path: str  # in the release repo, read at the new tag
    sdist: bool = True  # the helpers' manifest reads outside its folder, so an sdist of it would hold no code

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

    @property
    def index_pin(self) -> re.Pattern[str]:
        """An exact version resolved from whatever package index the machine configures."""
        name = self.name.replace("-", "[-_]")
        return re.compile(rf"^\s*{name}\s*==\s*(\d+\.\d+\.\d+)(?=\s*(?:[;#\\]|$))", re.MULTILINE)

    @property
    def wheel_pin(self) -> re.Pattern[str]:
        """A wheel committed in the repo, pinned by a relative `file:` path: (path, version)."""
        name = self.name.replace("-", "[-_]")
        return re.compile(rf"^\s*{name}\s*@\s*file:(?!/)([^\s#;]*{self.module}-(\d+\.\d+\.\d+)-[^\s/#;]*\.whl)",
                          re.MULTILINE)


RATCHETS = Package("fleet-ratchets", "ratchets", ".", ("{python}", "-m", "fleet_ratchets.run_ratchets"),
                   "docs/ratchets/general/ratchets-changelog.md")
HELPERS = Package("fleet-helpers", "helpers", "config/helpers_package", (), "docs/shared-code/helpers-changelog.md",
                  sdist=False)
PACKAGES = (RATCHETS, HELPERS)


@dataclass(frozen=True)
class Config:
    enabled: bool
    forge: str  # empty: derived from the remote's host
    remote: str
    base: str
    requirements: str
    gate: tuple[str, ...]
    gate_timeout: int
    source: str  # empty until `with_source` resolves it
    package: Package = RATCHETS
    wheel_sha256: str = ""  # the digest an index pin records


@dataclass(frozen=True)
class Outcome:
    state: str  # disabled | none | held | exists | opened | pushed | merged | failed | unknown | error
    exit: int
    detail: str
    old: str = ""  # the version the repo pins, and the one the bump moves it to
    new: str = ""
    held: str = ""  # the gate result (fail | unknown), or `broke-main`, that left the bump for a person
    tree: str = ""  # the git tree a merged bump's gate passed on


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
    forge = table.get("forge", "")
    if "forge" in table and forge not in FORGES:
        raise ValueError(f"[{package.table}] forge must be one of {', '.join(FORGES)}")
    gate = table.get("gate", list(package.default_gate))
    if not gate and not table.get("enabled", False):
        gate = ["{python}"]  # a repo not on the bot is reported disabled, not misconfigured
    if not isinstance(gate, list) or not gate or not all(isinstance(g, str) for g in gate):
        raise ValueError(f"[{package.table}] gate must be a non-empty list of strings")
    if not isinstance(table.get("enabled", False), bool):
        raise ValueError(f"[{package.table}] enabled must be true or false")
    digest = table.get("wheel_sha256", "")
    if digest and not (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise ValueError(f"[{package.table}] wheel_sha256 must be 64 lowercase hex characters")
    return Config(
        enabled=table.get("enabled", False),
        forge=forge,
        remote=str(table.get("remote", "origin")),
        base=str(table.get("base", "main")),
        requirements=str(table.get("requirements", "requirements.txt")),
        gate=tuple(gate),
        gate_timeout=int(table.get("gate_timeout", DEFAULT_GATE_TIMEOUT_S)),
        source=source or str(table.get("source", "")),
        package=package,
        wheel_sha256=digest,
    )


def pin_url(line: str) -> str:
    """The repository a pin line installs from: its `git+` URL, or the project a release file URL belongs to."""
    m = re.search(r"@\s*(\S+)", line.partition(" #")[0])
    if not m:
        return ""
    target = m[1]
    if target.startswith("git+"):
        url = target.removeprefix("git+").partition("#")[0]
        head, at, ref = url.rpartition("@")
        return head if at and "/" not in ref else url
    m = re.match(r"(https?://\S+?)(?:/-/|/releases/download/)", target)
    return m[1] if m else ""


def with_source(cfg: Config, root: Path, head: str = "HEAD") -> Config:
    """`cfg` with its release source: the table's (or `--source`), else the one a pin line at `head` names, else this
    machine's `scaffold_source`. ValueError when none says: no host is ever assumed.

    Both packages are released from one repository, so the other package's pin answers for a committed wheel.
    """
    if cfg.source:
        return cfg
    listed = run(["git", "grep", "-h", "-E", "^[[:space:]]*fleet[-_](ratchets|helpers)[[:space:]]*@", head, "--", cfg.requirements,
                  ":(glob)requirements*.txt"], root, step="read pin lines", ok=(0, 1)).splitlines()
    own = re.compile(rf"\s*{cfg.package.name.replace('-', '[-_]')}\b")
    urls = [pin_url(line) for line in sorted(listed, key=lambda line: not own.match(line))]
    source = next(filter(None, urls), "") or _forge.machine_config().get("scaffold_source", "")
    if not isinstance(source, str) or not source:
        raise ValueError(f"no package source configured: set `source` in [{cfg.package.table}], pin by "
                         "`git+<url>@<tag>`, or set `scaffold_source` in this machine's ~/.fleet/fleet.toml")
    return replace(cfg, source=source)


def forge_of(cfg: Config, root: Path) -> _forge.Forge:
    return _forge.connect(root, cfg.remote, cfg.forge, run)


def _pin_match(requirements: str, package: Package) -> tuple[re.Match[str], int] | None:
    """The package's pin line and the group holding its version: a release URL, an index pin, else a committed wheel."""
    for pattern, group in ((package.pin, 1), (package.index_pin, 1), (package.wheel_pin, 2)):
        if m := pattern.search(requirements):
            return m, group
    return None


def is_pinned(requirements: str, package: Package = RATCHETS) -> bool:
    return _pin_match(requirements, package) is not None


def pinned(requirements: str, package: Package = RATCHETS) -> str:
    """The version the requirements text pins; ValueError when the package has no pin line."""
    found = _pin_match(requirements, package)
    if not found:
        raise ValueError(f"no `{package.name} @ ...{package.tag_prefix}<version>...`, `{package.name}==<version>` or "
                         f"`{package.name} @ file:<path>/{package.module}-<version>-...whl` pin line")
    return found[0][found[1]]


def committed_wheel(requirements: str, package: Package = RATCHETS) -> str | None:
    """The repo path of the wheel the pin names, or None for any other pin."""
    found = _pin_match(requirements, package)
    return found[0][1] if found and found[0].re == package.wheel_pin else None


def is_index_pin(requirements: str, package: Package = RATCHETS) -> bool:
    found = _pin_match(requirements, package)
    return found is not None and found[0].re == package.index_pin


def repin(requirements: str, old: str, new: str, package: Package = RATCHETS) -> str:
    """The requirements text with the pin line moved from `old` to `new` (tag and wheel name alike)."""
    found = _pin_match(requirements, package)
    if not found:
        raise ValueError("no pin line to move")
    m, group = found
    if m.re == package.index_pin:
        return requirements[:m.start(group)] + new + requirements[m.end(group):]
    start = requirements.rfind("\n", 0, m.start(group)) + 1
    end = requirements.find("\n", m.end(group))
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
    """Where a reviewer reads the entry: its anchor on GitHub or GitLab, else the file at the tag.

    A source that is not a URL is a folder on this machine, and a pull request is public text: it is never named.
    Nor is a credential a URL carries.
    """
    tag = f"{package.tag_prefix}{ver}"
    where = "a local release source"
    if re.match(r"^(https?://|ssh://|[^/\\@]+@[^/\\:]+:)", source):
        host, slug = remote_slug(source)
        scheme = "http" if source.startswith("http://") else "https"
        where, forge = f"{scheme}://{host}/{slug}", _forge.kind_of(host)
        if forge != "none":
            anchor = re.sub(r"[^a-z0-9 -]", "", f"{ver} ({kind})".lower()).replace(" ", "-")
            return f"{where}/{'-/' if forge == 'gitlab' else ''}blob/{tag}/{package.changelog}#{anchor}"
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


def forge_open(cfg: Config, root: Path, branch: str, title: str, body: str) -> str:
    """Open the pull (merge) request; its URL."""
    return forge_of(cfg, root).open_request(branch, cfg.base, title, body)


def forge_merge(cfg: Config, root: Path, branch: str) -> bool:
    """Squash-merge the request; True only once the forge reports it merged."""
    return forge_of(cfg, root).merge_request(branch)


def open_bumps(cfg: Config, root: Path) -> list[StalePr]:
    """The open bump requests from the bot's own branches of this repo, aimed at its base; none without a forge."""
    forge, prefix = forge_of(cfg, root), cfg.package.branch_prefix
    return [StalePr(number, branch) for number, branch in (forge.open_requests(cfg.base) if forge.kind != "none" else [])
            if branch.startswith(prefix) and _VERSION.fullmatch(branch.removeprefix(prefix))]


def forge_close(cfg: Config, root: Path, stale: StalePr, pin: str) -> bool:
    """Close the request with a note and drop its branch; True only once the forge reports it closed."""
    if not forge_of(cfg, root).close_request(stale.number, f"Superseded: {cfg.base} already pins {pin}."):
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


def gate_call(cfg: Config, root: Path, overlay: Path) -> tuple[list[str], dict[str, str]] | None:
    """The configured gate's command and environment against the overlay package; None when the repo has no `.venv`.

    The caller's own `PYTHONPATH` is left out: a folder it names could shadow the repo's modules and fail its gate.
    The security scan reads the whole tree: a new rule bites in files a bump does not touch.
    """
    python = venv_python(root)
    if not python.is_file():
        return None
    return ([part.replace("{python}", str(python)) for part in cfg.gate],
            {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": str(overlay), "FLEET_SECURITY_SCAN": "full",
             "PATH": os.pathsep.join((str(python.parent), os.environ.get("PATH", "")))})


def run_gate(cfg: Config, root: Path, tree: Path, overlay: Path) -> tuple[str, str]:
    """(pass | fail | unknown, detail) of the configured gate, run in `tree` against the overlay package."""
    call = gate_call(cfg, root, overlay)
    if call is None:
        return "unknown", "the repo has no .venv to run the gate in"
    cmd, env = call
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


def checkout(source: str, ref: str, dest: Path) -> None:
    """Check one ref of `source` out into the new folder `dest`, with the line endings of the commit.

    `source` is anything git fetches from: a URL, a clone or a bundle file. A build from the files is compared with a
    recorded digest, so this machine's `core.autocrlf` must not change them.
    """
    run(["git", "init", "-q", str(dest)], step="init source")
    run(["git", "config", "core.autocrlf", "false"], dest, step="init source")
    shallow = [] if Path(source).is_file() else ["--depth", "1"]  # git never answers a shallow fetch from a bundle
    run(["git", "fetch", "-q", *shallow, source, ref], dest, step="fetch release tag")
    run(["git", "checkout", "-q", "FETCH_HEAD"], dest, step="check out release tag")


def fetch_release(source: str, ver: str, dest: Path, package: Package = RATCHETS) -> tuple[str, str] | None:
    """Check the tagged source out into `dest` (a new folder); its changelog entry, None when it has none."""
    tag = f"refs/tags/{package.tag_prefix}{ver}"
    checkout(source, f"{tag}:{tag}", dest)
    log = dest / package.changelog
    return changelog_entry(log.read_text(encoding="utf-8"), ver) if log.is_file() else None


def recorded_wheel(src: Path, tag: str) -> str:
    """The wheel's SHA-256 as the tag in the fetched source records it; Unconfirmed when it records none."""
    digest = _files.tag_record(src, tag).get("wheel_sha256", "")
    if not digest:
        raise Unconfirmed(f"verify release wheel: {tag} records no wheel SHA-256, so no wheel can be checked against it")
    return digest


def release_wheel(src: Path, tag: str, package: Package, work: Path) -> bytes:
    """The release's wheel, built from the fetched source; only when its bytes have the digest the tag records."""
    digest = recorded_wheel(src, tag)
    data = _files.build(src, package.folder, work / "dist")[0].read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise StepError(f"verify release wheel: a build of {tag} does not match the SHA-256 the tag records")
    return data


def restamp(tree: Path, stale: str, fresh: str) -> None:
    """Replace one digest with another in every tracked text file that holds it (a test, a `.sha256` file)."""
    named = run(["git", "grep", "-z", "-l", "-I", "-F", stale], tree, step="find wheel digest", ok=(0, 1))
    for name in filter(None, named.split("\0")):
        path = tree / name
        path.write_bytes(path.read_bytes().replace(stale.encode(), fresh.encode()))  # runtime-write-exempt: the pinned digest, in the bot's temp worktree
        run(["git", "add", "--", name], tree, step="stage wheel digest")


def move_wheel(tree: Path, data: bytes, old: str, new: str) -> None:
    """Stage the verified release wheel at `new` in place of the committed one at `old`, and its digest wherever pinned."""
    old_path, new_path = tree / old, tree / new
    if not old_path.is_file() or not new_path.resolve().is_relative_to(tree.resolve()):
        raise StepError(f"replace wheel: the pin's {old} is not a wheel committed in this repo")
    stale = hashlib.sha256(old_path.read_bytes()).hexdigest()
    run(["git", "rm", "-q", "--", old], tree, step="remove old wheel")
    new_path.parent.mkdir(parents=True, exist_ok=True)  # runtime-write-exempt: git rm took the emptied folder of the temp worktree
    new_path.write_bytes(data)  # runtime-write-exempt: the release wheel, in the bot's temp worktree
    run(["git", "add", "-f", "--", new], tree, step="stage wheel")
    restamp(tree, stale, hashlib.sha256(data).hexdigest())


def move_index_digest(tree: Path, cfg: Config, digest: str, new: str, work: Path) -> None:
    """Hold the wheel this machine's index serves at `new` to the tag's digest, then record it in `.fleet.toml`."""
    served = work / "served"
    run([sys.executable, "-m", "pip", "download", "-q", "--disable-pip-version-check", "--no-deps", "--no-cache-dir",
         "--only-binary", ":all:", "-d", str(served), f"{cfg.package.name}=={new}"], step="download from the package index")
    wheels = list(served.glob("*.whl"))
    if len(wheels) != 1 or _files.sha256(wheels[0]) != digest:
        raise StepError(f"verify index wheel: the index's {cfg.package.name} {new} does not match the SHA-256 the tag records")
    if cfg.wheel_sha256:
        restamp(tree, cfg.wheel_sha256, digest)
        return
    path = tree / ".fleet.toml"
    text, count = re.subn(rf"(?m)^(\[{cfg.package.table}\][^\r\n]*)(\r?\n|$)",
                          lambda m: f'{m[1]}{m[2] or chr(10)}wheel_sha256 = "{digest}"{m[2] or chr(10)}',
                          path.read_bytes().decode("utf-8"), count=1)
    if not count:
        raise StepError(f"record wheel digest: .fleet.toml has no [{cfg.package.table}] heading to put it under")
    path.write_bytes(text.encode("utf-8"))  # runtime-write-exempt: the pinned digest, in the bot's temp worktree
    run(["git", "add", ".fleet.toml"], tree, step="stage wheel digest")


def move_pin(tree: Path, cfg: Config, src: Path, old: str, new: str, work: Path) -> None:
    """Stage the pin at `new`, with the wheel or the digest its shape carries, verified against the release tag."""
    req, package, tag = tree / cfg.requirements, cfg.package, f"{cfg.package.tag_prefix}{new}"
    text = req.read_text(encoding="utf-8")
    moved, wheel = repin(text, old, new, package), committed_wheel(text, package)
    if wheel:
        move_wheel(tree, release_wheel(src, tag, package, work), wheel, committed_wheel(moved, package) or wheel)
    elif is_index_pin(text, package):
        move_index_digest(tree, cfg, recorded_wheel(src, tag), new, work)
    req.write_text(moved, encoding="utf-8", newline="\n")  # runtime-write-exempt: the pin, in the bot's temp worktree
    run(["git", "add", cfg.requirements], tree, step="stage pin")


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
        move_pin(tree, cfg, src, old, new, work)
        run(["git", "commit", "-q", "-m", f"chore: bump {package.name} to {new}", "-m",
             f"A {kind} release; its changelog entry gives the reason."], tree, step="commit pin")
        judged = run(["git", "rev-parse", "HEAD^{tree}"], tree, step="read tree").strip()

        overlay = work / "overlay" / "site-packages"
        try:
            install_release(src, overlay, package)
            gate = run_gate(cfg, root, tree, overlay)
        except StepError as exc:
            gate = ("unknown", f"the release did not install: {exc}")
        decision = merge_decision(gate[0], entry is not None)

        run(["git", "push", "-q", cfg.remote, f"{branch}:{branch}"], tree, step="push bump branch")
        summary = f"version={new} kind={kind} gate={gate[0]} ({gate[1]})"
        held = "" if gate[0] == "pass" else gate[0]
        if forge_of(cfg, root).kind == "none":
            return Outcome("pushed", 0, f"{summary} merged=no reason=no forge to merge through", held=held)
        url = forge_open(cfg, root, branch, f"chore: bump {package.name} to {new}",
                         body_text(cfg, old, new, kind, entry, gate, decision))
        if not decision[0]:
            return Outcome("opened", 0, f"{summary} merged=no reason={decision[1]} url={url}", held=held)
        if forge_merge(cfg, root, branch):
            return Outcome("merged", 0, f"{summary} merged=yes url={url}", tree=judged)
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


def check_repo(root: Path, source: str | None, package: Package = RATCHETS,
               broke: frozenset[str] = frozenset()) -> Outcome:
    """One repo end to end: config, pin, newest release, then a bump when one is due and is not in `broke`."""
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
        try:
            cfg = with_source(cfg, root, head)
        except ValueError as exc:
            return Outcome("error", 2, str(exc))
    except StepError as exc:
        return _stopped(exc)
    said, stale_exit = close_stale(cfg, root, old)
    outcome = _bump_if_due(root, cfg, head, old, broke)
    return replace(outcome, detail=outcome.detail + said, exit=max(outcome.exit, stale_exit, key=EXIT_RANK.__getitem__),
                   old=old)


def _stopped(exc: StepError) -> Outcome:
    return Outcome("unknown", 3, str(exc)) if isinstance(exc, Unconfirmed) else Outcome("failed", 1, str(exc))


def _bump_if_due(root: Path, cfg: Config, head: str, old: str, broke: frozenset[str]) -> Outcome:
    """Move the pin from `old` to the newest release when there is one the bot has not handled."""
    package, newest = cfg.package, ""
    try:
        versions = released(cfg.source, package)
        if not versions:
            return Outcome("unknown", 3, f"the package source has no `{package.tag_prefix}*` release tag, so the newest "
                           "release is not known: push the release tags to it")
        newest = versions[-1]
        if version(newest) <= version(old):
            return Outcome("none", 0, f"pinned={old} newest={newest}", new=old)
        if newest in broke:
            return Outcome("held", 0, f"version={newest} broke {cfg.base} after an earlier merge and was reverted",
                           new=newest, held="broke-main")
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


def check_alone(root: Path, source: str | None, package: Package, broke: frozenset[str] = frozenset()) -> Outcome:
    """`check_repo`, with anything it raises turned into this repo's outcome so the next repo still runs."""
    try:
        return check_repo(root, source, package, broke)
    except Exception as exc:  # noqa: BLE001 -- one repo must never stop the run
        return Outcome("failed", 1, f"{type(exc).__name__}: {exc}")


def report(rows: list[tuple[str, str, Outcome]]) -> str:
    """The closing report: one line per repo and package."""
    lines = [f"REPORT {len(rows)} result(s): repo | package | from -> to | outcome | reason"]
    for repo, package, out in rows:
        lines.append(f"  {repo} | {package} | {out.old or '?'} -> {out.new or '?'} | {out.state} | {out.detail}")
    held = [f"{repo} {package} {out.new} gate={out.held}" for repo, package, out in rows if out.held]
    if held:
        lines.append(f"HELD={len(held)} bump(s) left open for a person: {'; '.join(held)}")
    return "\n".join(lines)


def post_merge() -> ModuleType:
    """The check that runs after the bumps. It imports this module, so it is loaded on use."""
    return importlib.import_module(".post_merge", __package__) if __package__ else importlib.import_module("post_merge")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", action="append", type=Path, help="a repo to check (repeatable); default the working folder")
    ap.add_argument("--source", help="where releases are tagged (a URL or a local repo); default: what the repo or this machine configures")
    args = ap.parse_args(argv)
    # A scheduled job's pipe is cp1252 on Windows, and one gate line it cannot encode would end the whole run.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]  # TextIOWrapper
    after = post_merge()
    options = after.Options(after.default_state_root())
    worst, rows = 0, []
    roots = list(dict.fromkeys(given.resolve() for given in args.repo or [Path.cwd()]))
    gated: dict[Path, dict[str, str]] = {}
    for root in roots:
        warn_retired(root)
        for package in PACKAGES:
            try:
                broke = after.broken_releases(options.state_root, root, package.name)
                outcome = check_alone(root, args.source, package, broke)
            except (OSError, ValueError) as exc:
                outcome = Outcome("unknown", 3, f"which releases broke this repo cannot be read: {exc}")
            if package is not RATCHETS and outcome.state == "disabled":
                continue  # a repo that never adopted the package has nothing to report
            print(f"BUMP={outcome.state} repo={root.name} package={package.name} {outcome.detail}", flush=True)
            rows.append((root.name, package.name, outcome))
            if outcome.tree:
                gated.setdefault(root, {})[outcome.tree] = package.name
            worst = max(worst, outcome.exit, key=EXIT_RANK.__getitem__)
    print(report(rows), flush=True)
    checked: int = after.run_all(roots, options, gated, args.source)
    return max(worst, checked, key=EXIT_RANK.__getitem__)


if __name__ == "__main__":
    sys.exit(main())
