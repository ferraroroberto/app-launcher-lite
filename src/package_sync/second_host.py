"""Whether a second git host holds the package source's releases: each tag and its files.

The releases are made on one git remote of the package source's checkout (``release_source_remote``);
a second remote (``release_second_remote``) holds its own copy. For the latest release of each
package, and every version a listed project pins, this compares the tag on both remotes, then the
files in the second host's GitLab package registry with the SHA-256 the release's tag records.
What cannot be established is ``unknown`` with its reason, never ``in-sync``.

Reading writes no ref: a tag object this checkout lacks is fetched with no destination. The git
options used here and by the publish stay within git 2.18, which a managed computer may still run.
:mod:`src.package_sync.second_host_publish` sends what is missing.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from src.clients import gitlab_packages, glab_cli
from src.git_utils import run_git_proc
from src.package_sync.origin import listed_pin
from src.package_sync.pins import PACKAGES, Package, version
from src.package_sync.provenance import GITLAB_REGISTRY
from src.package_sync.release_target import Detection
from src.package_sync.repos import PinnedRepo
from src.team_mirror import forge

logger = logging.getLogger(__name__)

IN_SYNC, MISSING_TAG, MISSING_FILES, DIFFERENT_COMMIT, UNKNOWN = (
    "in-sync", "missing-tag", "missing-files", "different-commit", "unknown")

_REPAIR = "Repair sends the files again with their digests"

#: A network git call against one remote.
NETWORK_TIMEOUT_S = 120
#: How long a finished check is shown again; the Check button reads both hosts anew.
CHECK_TTL_S = 10 * 60

_REMOTE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")
_RECORD = re.compile(r"^(commit|wheel_sha256|sdist_sha256)=([0-9a-f]{40,64})\s*$", re.MULTILINE)
#: The user part of a URL, which can hold a token.
_URL_USER = re.compile(r"(?<=://)[^/@\s]+@")


class HostError(RuntimeError):
    """A step against one of the two hosts failed; the message is the one the page shows."""


@dataclass(frozen=True)
class Target:
    checkout: Path
    source: str  # the remote the releases are made on
    remote: str  # the second host's remote


@dataclass(frozen=True)
class TagRef:
    object: str  # what the ref names: the tag object of an annotated tag
    commit: str  # the commit it leads to

    @property
    def annotated(self) -> bool:
        return self.object != self.commit


@dataclass(frozen=True)
class Release:
    package: Package
    version: str
    state: str
    why: str = ""
    source: Optional[TagRef] = None
    there: Optional[TagRef] = None
    latest: bool = True  # only the latest release of a package is sent unasked
    repairable: bool = False  # the files are listed without the digests that would prove them
    channel: str = ""  # where the second host keeps the files; empty when its remote was not read
    fix: str = ""  # what settles the state, where its reason does not say

    @property
    def tag(self) -> str:
        return f"{self.package.tag_prefix}{self.version}"

    def to_dict(self) -> Dict[str, Any]:
        return {"package": self.package.name, "version": self.version, "tag": self.tag,
                "state": self.state, "why": self.why, "latest": self.latest,
                "repairable": self.repairable, "channel": self.channel, "fix": self.fix}


def target_of(found: Detection) -> Optional[Target]:
    """The checkout and remotes to use; None while one of them is not known."""
    if not found.checkout or not found.second:
        return None
    return Target(Path(found.checkout), found.source, found.second)


def is_checkout(target: Optional[Target], folder: Path) -> bool:
    """Whether ``folder`` is the checkout whose releases go to the second host."""
    if target is None:
        return False
    try:
        return target.checkout.resolve() == folder.resolve()
    except OSError:
        return False


def config_problem(target: Target) -> str:
    """Why the settings cannot be used; empty when they can."""
    for name in (target.source, target.remote):
        if not _REMOTE_NAME.fullmatch(name):  # it reaches git as an argument
            return "a release remote in the settings is not a git remote name"
    if target.source == target.remote:
        return "the two release remotes in the settings are the same"
    if not (target.checkout / ".git").exists():
        return "the release checkout in the settings is not a git checkout"
    return ""


def clean(text: str) -> str:
    """``text`` without a token or the user part of a URL."""
    return glab_cli.scrub(_URL_USER.sub("", text))


def git(target: Target, args: Sequence[str], step: str) -> str:
    """One git command in the checkout; :class:`HostError` naming ``step`` when it does not succeed."""
    proc = run_git_proc(target.checkout, list(args), timeout=NETWORK_TIMEOUT_S, no_prompt=True)
    if proc is None:
        raise HostError(f"{step}: git did not finish")
    if proc.returncode != 0:
        lines = [line.strip() for line in (proc.stderr or proc.stdout or "").splitlines() if line.strip()]
        said = next((x for x in lines if x.startswith(("!", "fatal:", "error:"))), lines[-1] if lines else "")
        raise HostError(f"{step}: {clean(said) or 'exit ' + str(proc.returncode)}")
    return proc.stdout


def read_tags(target: Target, remote: str) -> Dict[str, TagRef]:
    """Every release tag on ``remote``, by name."""
    out = git(target, ["ls-remote", "--tags", remote, *(f"refs/tags/{p.tag_prefix}*" for p in PACKAGES)],
              f"reading the tags on {remote}")
    refs: Dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        refs[ref.strip().removeprefix("refs/tags/")] = sha.strip()
    return {name: TagRef(sha, refs.get(f"{name}^{{}}", sha)) for name, sha in refs.items() if not name.endswith("^{}")}


def _versions(package: Package, tags: Dict[str, TagRef]) -> List[str]:
    """The versions of ``package`` among ``tags``, oldest first."""
    found = []
    for name in tags:
        ver = name.removeprefix(package.tag_prefix)
        if ver != name and re.fullmatch(r"\d+\.\d+\.\d+", ver):
            found.append(ver)
    return sorted(found, key=version)


def _wanted(pinned: Sequence[PinnedRepo], tags: Dict[str, TagRef]) -> List[Tuple[Package, str, bool]]:
    """The releases to look at: each package's latest (flagged so), and every version a listed project pins."""
    wanted: List[Tuple[Package, str, bool]] = []
    for package in PACKAGES:
        found: Set[str] = {listed_pin(row)[0] for row in pinned if row.package.name == package.name}
        latest = _versions(package, tags)[-1:]
        found.update(latest)
        wanted += [(package, v, v in latest) for v in sorted(found, key=version, reverse=True)]
    return wanted


def _recorded(target: Target, tag: str, ref: TagRef) -> List[str]:
    """The SHA-256 of each release file as the source host's tag records it; empty when it records none."""
    if not ref.annotated:
        return []
    have = run_git_proc(target.checkout, ["cat-file", "-e", ref.object])
    if have is None or have.returncode != 0:
        git(target, ["fetch", "-q", "--no-tags", target.source, f"refs/tags/{tag}"],
            "reading the release's tag")
    record = dict(_RECORD.findall(git(target, ["cat-file", "tag", ref.object], "reading the release's tag")))
    if record and record.get("commit") != ref.commit:
        raise HostError("the release's tag records another commit than it points at")
    return [record[key] for key in ("wheel_sha256", "sdist_sha256") if key in record]


class Registry:
    """The second host's package registry, each package's versions listed once per check."""

    def __init__(self, target: Target, gitlab_host: str) -> None:
        url = git(target, ["remote", "get-url", target.remote], f"reading the remote {target.remote}").strip()
        self._known = forge.source_of(url, gitlab_host) == forge.GITLAB
        self._at = forge.remote_of(url)
        self._ids: Dict[str, Dict[str, List[int]]] = {}
        self.channel = GITLAB_REGISTRY if self._known else "git tags only"

    def digests(self, package: str, ver: str) -> Set[str]:
        if not self._known:
            raise HostError("release files can be checked only on gitlab.com or the GitLab host Settings names")
        if package not in self._ids:
            self._ids[package] = gitlab_packages.package_ids(self._at.path, package, self._at.host)
        ids = self._ids[package].get(ver, [])
        return gitlab_packages.file_digests(self._at.path, ids, self._at.host) if ids else set()

    def delete_hashless(self, package: str, ver: str) -> None:
        """Delete the one package version whose files are listed without digests, and see it gone.

        Refused when the registry no longer lists it so, or lists that version more than once.
        """
        try:
            hashless = gitlab_packages.NO_DIGEST in self.digests(package, ver)
        except gitlab_packages.DigestsOmitted:
            hashless = True
        ids = self._ids[package].get(ver, [])
        if not hashless:
            raise HostError(f"{package} {ver} is no longer listed without digests, so nothing was deleted; check again")
        if len(ids) != 1:
            raise HostError(f"the registry lists {package} {ver} {len(ids)} times, so nothing was deleted; "
                            "settle it there by hand")
        gitlab_packages.delete_package(self._at.path, ids[0], self._at.host)
        del self._ids[package]
        try:
            left = gitlab_packages.package_ids(self._at.path, package, self._at.host).get(ver)
        except glab_cli.GlabError as exc:
            raise HostError(f"the registry accepted the delete of {package} {ver}, but it could not be confirmed: {exc}") from exc
        if left:
            raise HostError(f"the registry accepted the delete but still lists {package} {ver}; check again")


def _judge(target: Target, package: Package, ver: str, latest: bool, ours: Dict[str, TagRef], theirs: Dict[str, TagRef],
           registry: Registry) -> Release:
    tag = f"{package.tag_prefix}{ver}"
    source, there = ours.get(tag), theirs.get(tag)

    def at(state: str, why: str = "", repairable: bool = False, fix: str = "") -> Release:
        return Release(package, ver, state, why, source, there, latest, repairable, registry.channel, fix)

    if source is None:
        return at(UNKNOWN, f"{target.source} has no such release tag",
                  fix=f"release {ver} on {target.source}, or pin a released version")
    if there is None:
        return at(MISSING_TAG, fix="Publish sends it")
    if there.commit != source.commit:
        return at(DIFFERENT_COMMIT, f"the tag on {target.remote} points at another commit; Publish skips it and "
                                    "never moves it, so settle it there by hand")
    hashless = f"the tag is there, but its files could not be checked: {gitlab_packages.OMITS_DIGESTS}"
    try:
        recorded = _recorded(target, tag, source)
        if not recorded:
            return at(UNKNOWN, "the tag is there, but it records no file digests to check the files against; "
                               "only a new release can be checked", fix="make a new release, whose tag records them")
        found = registry.digests(package.name, ver)
    except gitlab_packages.DigestsOmitted:
        return at(UNKNOWN, hashless, repairable=True, fix=_REPAIR)
    except (HostError, glab_cli.GlabError) as exc:
        return at(UNKNOWN, f"the tag is there, but its files could not be checked: {exc}",
                  fix="clear that error (Settings > Folders shows the glab sign-in), then Check")
    left = [digest for digest in recorded if digest not in found]
    if left and gitlab_packages.NO_DIGEST in found:  # an unmatched file may be the one listed without a digest
        return at(UNKNOWN, hashless, repairable=True, fix=_REPAIR)
    if left:
        return at(MISSING_FILES, f"{len(left)} of {len(recorded)} files are not there with the recorded SHA-256", fix="Publish sends them")
    return at(IN_SYNC)


def releases(target: Target, pinned: Sequence[PinnedRepo], gitlab_host: str) -> List[Release]:
    """Each release's state on the second host, read now; :class:`HostError` when a host does not answer."""
    problem = config_problem(target)
    if problem:
        raise HostError(problem)
    ours, theirs = read_tags(target, target.source), read_tags(target, target.remote)
    registry = Registry(target, gitlab_host)
    return [_judge(target, package, ver, latest, ours, theirs, registry)
            for package, ver, latest in _wanted(pinned, ours)]


def read_again(target: Target, release: Release, gitlab_host: str) -> Release:
    """``release`` as the second host has it now."""
    ours = {release.tag: release.source} if release.source else {}
    return _judge(target, release.package, release.version, release.latest, ours,
                  read_tags(target, target.remote), Registry(target, gitlab_host))


_lock = threading.Lock()
_last: Optional[Tuple[float, Target, Dict[str, Any]]] = None
_generation = 0


def forget() -> None:
    """Drop the kept check, and one still being read: the hosts may have changed under it."""
    global _last, _generation
    with _lock:
        _last = None
        _generation += 1


def kept(target: Target) -> Optional[Dict[str, Any]]:
    """The last check of this target while it is fresh enough to show; None when it must be read."""
    with _lock:
        if _last and _last[1] == target and time.monotonic() - _last[0] < CHECK_TTL_S:
            return _last[2]
    return None


def check(target: Target, pinned: Sequence[PinnedRepo], gitlab_host: str) -> Dict[str, Any]:
    """``{releases, error, checked_at}``, read now and kept for :func:`kept`.

    When a host does not answer there is an ``error``, and each pinned release reads ``unknown``.
    """
    global _last
    with _lock:
        generation = _generation
    error = ""
    try:
        found = releases(target, pinned, gitlab_host)
    except HostError as exc:
        error = str(exc)
        logger.warning("⚠️ packages: the releases on the second host could not be checked (%s)", error)
        found = [Release(package, ver, UNKNOWN, "not checked", latest=latest,
                         fix="clear the error above, then Check")
                 for package, ver, latest in _wanted(pinned, {})]
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    body = {"releases": [r.to_dict() for r in found], "error": error or None, "checked_at": stamp}
    with _lock:
        if generation == _generation:
            _last = (time.monotonic(), target, body)
    return body
