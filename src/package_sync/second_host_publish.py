"""Send the releases a second git host lacks: the tag, then the files, through the package source's publisher.

Unasked, only the latest release of each package is sent; an older pinned one goes only when the
owner picks its tag. Each release is checked again first. A missing tag is fetched from the source remote and pushed,
never forced; a tag that is there and points somewhere else is refused and left to the owner.
Then the checkout's own ``scripts/tools/ratchets_release.py --publish`` runs, a dry run first. It
rebuilds the files from the tag, compares them with the digests the tag records, uploads what is
missing and reads each file back. ``--publish`` alone runs no gate. It takes the version from its
candidate tree, so it is given a temporary worktree of the release's tag.

The publisher answers once, at its end, for the build, the upload and its own read back. What the
host lists is therefore read again here, as a step with its own result, and a release is published
only when both agree.

A repair is for a release whose files the host lists without digests, which nothing can confirm. The
host refuses the same version twice, so that one package version is deleted first, and only after the
dry run has rebuilt its files with the recorded digests.

Credentials stay with git and ``glab``: the publisher gets this process's environment and nothing else.
"""

from __future__ import annotations

import ast
import logging
import re
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Dict, Optional, Sequence, Tuple

from src.clients import glab_cli
from src.installer import venv_python
from src.package_sync.move import Context, run_command
from src.package_sync.provenance import GITLAB_REGISTRY
from src.package_sync.release_target import PUBLISHER
from src.package_sync.repos import PinnedRepo
from src.package_sync.second_host import (
    DIFFERENT_COMMIT,
    IN_SYNC,
    MISSING_FILES,
    MISSING_TAG,
    UNKNOWN,
    HostError,
    Registry,
    Release,
    Target,
    clean,
    forget,
    git,
    read_again,
    read_tags,
    releases,
)
from src.progress.run_tracker import RUNNING
from src.progress.step_tracker import ItemSteps, StepProgress, plan_item

logger = logging.getLogger(__name__)

#: The publish in flight, or the last one.
RUN = StepProgress()

#: It installs a build backend, builds and uploads; past this the result is unknown.
PUBLISH_TIMEOUT_S = 1800

#: The publisher's upload code, in the release checkout.
UPLOADER = Path("scripts") / "ratchets" / "update_bot" / "forge.py"
_UPLOAD_PATH, _DIGEST_FIELD = "packages/pypi", "sha256_digest="
NO_DIGESTS_SENT = "the publisher still sends no digests: pull the release checkout"

DRY_RUN, PUBLISHED, TAG_ONLY = "dry-run", "published", "tag-only"
REFUSED, FAILED, SKIPPED = "refused", "failed", "skipped"

#: The steps of one release, in order, by key.
TAG, DRY, DELETE, UPLOAD, READ_BACK = "tag", "dry-run", "delete", "upload", "read-back"
_LINE = re.compile(r"^PUBLISH=(?P<state>\S+)(?: channel=(?P<channel>\S+) version=(?P<version>\S+))?(?: (?P<detail>.*))?$",
                   re.MULTILINE)


def running() -> bool:
    return (RUN.snapshot() or {}).get("state") == RUNNING


def sends_digests(checkout: Path) -> Optional[bool]:
    """Whether the checkout's publisher sends each file's SHA-256 with its GitLab upload; None when its code does not tell."""
    try:
        tree = ast.parse((checkout / UPLOADER).read_text(encoding="utf-8"))
    except (OSError, ValueError, SyntaxError) as exc:
        logger.warning("⚠️ packages: the publisher's upload code could not be read (%s)", type(exc).__name__)
        return None
    uploads = []
    for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
        if any(isinstance(arg, ast.Constant) and arg.value == _UPLOAD_PATH for arg in call.args):
            uploads.append(any(isinstance(node, ast.Constant) and str(node.value).startswith(_DIGEST_FIELD)
                               for node in ast.walk(call)))
    return all(uploads) if uploads else None


def repair_problem(target: Target) -> str:
    """Why a repair cannot start; empty when it can. A repair without digests would delete a version for nothing."""
    sends = sends_digests(target.checkout)
    if sends is None:
        return "could not tell whether the release checkout's publisher sends digests: pull the release checkout"
    return "" if sends else NO_DIGESTS_SENT


def step_labels(release: Release, *, repair: bool = False) -> Dict[str, str]:
    """The steps ``release`` goes through, each with the words the page shows."""
    labels = {TAG: "Push the tag" if release.state == MISSING_TAG else "Check the tag", DRY: "Dry run"}
    if repair:
        labels[DELETE] = "Delete the old files"
    return {**labels, UPLOAD: "Build and upload", READ_BACK: "Read the digests back"}


def _send_tag(target: Target, release: Release) -> str:
    """Bring the release's tag here and push it where it is missing; what was done, in words."""
    tag, source, ref = release.tag, release.source, f"refs/tags/{release.tag}"
    git(target, ["fetch", "-q", "--no-tags", target.source, f"{ref}:{ref}"], f"fetching the tag from {target.source}")
    if source is None or git(target, ["rev-parse", ref], "reading the fetched tag").strip() != source.object:
        raise HostError(f"this checkout's {tag} is not the one on {target.source}")
    if release.state != MISSING_TAG:
        return "the tag was there"
    git(target, ["push", "-q", target.remote, f"{ref}:{ref}"], f"pushing the tag to {target.remote}")
    there = read_tags(target, target.remote).get(tag)
    if there != source:
        seen = ("does not list the tag" if there is None else
                "lists the tag at another commit" if there.commit != source.commit else
                "lists another tag object for this commit")
        raise HostError(f"git accepted the push, but {target.remote} then {seen}")
    return "the tag was pushed"


def _publisher(target: Target, release: Release, tree: Path, *, dry_run: bool) -> Tuple[str, str]:
    """(state, detail) of the publisher's one line for the second remote; ``unknown`` when it gave none."""
    argv = [str(venv_python(target.checkout)), str(target.checkout / PUBLISHER),
            "--package", release.package.tag_prefix.removesuffix("-v"),
            "--candidate", str(tree), "--publish", "--remote", target.remote, *(["--dry-run"] if dry_run else [])]
    code, out = run_command(argv, target.checkout, PUBLISH_TIMEOUT_S, None, Context(sessions=lambda: []))
    lines = list(_LINE.finditer(out))
    if code is None or not lines:
        last = [line.strip() for line in out.splitlines() if line.strip()][-1:]
        return UNKNOWN, clean(f"the publisher gave no result: {last[0] if last else 'no output'}")
    said = lines[-1]
    state, detail = said["state"], clean(said["detail"] or "")
    if state == "error":
        return FAILED, detail
    if said["channel"] and (said["channel"], said["version"]) != (target.remote, release.version):
        return UNKNOWN, f"the publisher answered for {said['channel']} {said['version']}"
    if code != 0 and state not in (FAILED, UNKNOWN):
        return UNKNOWN, f"the publisher said {state} but ended with exit {code}"
    return state, detail


def _send_files(target: Target, release: Release, gitlab_host: str, steps: ItemSteps,
                before: Callable[[], None] = lambda: None) -> Tuple[str, str]:
    """The publisher's dry run, ``before``, its real run and the read back, from a throwaway worktree."""
    work = Path(tempfile.mkdtemp(prefix="release-publish-"))
    tree = work / "tree"
    try:
        with steps.step(DRY) as end:
            if not (target.checkout / PUBLISHER).is_file():
                raise HostError("the release checkout has no publisher; pull it and try again")
            if not venv_python(target.checkout).is_file():
                raise HostError("the release checkout has no .venv to run its publisher with")
            git(target, ["worktree", "add", "--detach", str(tree), f"refs/tags/{release.tag}"],
                "checking the release out")
            state, detail = _publisher(target, release, tree, dry_run=True)
            if state != DRY_RUN:
                end.set(state if state == FAILED else UNKNOWN, detail)
        if state != DRY_RUN:
            return end.state, f"dry run: {detail}"
        before()
        with steps.step(UPLOAD) as end:
            state, detail = _publisher(target, release, tree, dry_run=False)
            state = UNKNOWN if state == DRY_RUN else state
            if state not in (PUBLISHED, TAG_ONLY):
                end.set(state if state == FAILED else UNKNOWN, detail)
        return _read_back(target, release, gitlab_host, steps, state, detail)
    finally:
        # A checkout that never happened leaves nothing to remove.
        if tree.exists():
            try:
                git(target, ["worktree", "remove", "--force", str(tree)], "removing the release's worktree")
            except HostError as exc:
                logger.warning("⚠️ packages: %s", exc)
        shutil.rmtree(work, ignore_errors=True)


def _read_back(target: Target, release: Release, gitlab_host: str, steps: ItemSteps, state: str,
               detail: str) -> Tuple[str, str]:
    """The publisher's word, held against what the host lists now.

    A failed publish has nothing to read, and only a GitLab package registry can be read from here:
    for any other host the publisher's own read back is the word.
    """
    if state in (FAILED, TAG_ONLY) or release.channel != GITLAB_REGISTRY:
        return state, detail
    with steps.step(READ_BACK) as end:
        try:
            now = read_again(target, release, gitlab_host)
        except (HostError, glab_cli.GlabError) as exc:
            end.set(UNKNOWN, clean(str(exc)))
            return UNKNOWN, f"{detail}; the files could not be read back: {end.reason}"
        if now.repairable:
            end.set(UNKNOWN, NO_DIGESTS_SENT)
            return UNKNOWN, NO_DIGESTS_SENT
        if now.state != IN_SYNC:
            end.set(UNKNOWN, f"the host now reads {now.state}: {now.why}")
            if state == PUBLISHED:
                return UNKNOWN, f"the publisher said published, but {end.reason}"
    return state, detail


def publish_one(target: Target, release: Release, gitlab_host: str, steps: ItemSteps) -> Dict[str, str]:
    """Send one release; its result, where only ``published`` means the host reports the recorded files."""
    state, detail, sent = UNKNOWN, release.why, ""
    if release.state == DIFFERENT_COMMIT:
        state, detail = SKIPPED, release.why
    elif release.state == MISSING_FILES and release.there != release.source:
        state, detail = REFUSED, f"{target.remote} has its own tag for this commit; an existing tag is never moved"
    elif release.state in (MISSING_TAG, MISSING_FILES):
        try:
            with steps.step(TAG):
                sent = _send_tag(target, release)
            state, detail = _send_files(target, release, gitlab_host, steps)
        except HostError as exc:
            state, detail = FAILED, str(exc)
    return _result(target, release, state, sent, detail)


def repair_one(target: Target, release: Release, gitlab_host: str, steps: ItemSteps) -> Dict[str, str]:
    """Replace one release's digest-less package version; ``published`` only when every digest reads back."""
    package, ver, done = release.package.name, release.version, ""
    problem = repair_problem(target)
    if not release.repairable:
        problem = "its files are not listed without digests, so there is nothing to repair"
    elif release.there != release.source:
        problem = f"{target.remote} has its own tag for this commit; an existing tag is never moved"
    if problem:
        return _result(target, release, REFUSED, problem)

    def replace() -> None:
        nonlocal done
        with steps.step(DELETE):
            Registry(target, gitlab_host).delete_hashless(package, ver)
        done = "the package version without digests was deleted"
        logger.info("ℹ️ packages: deleted %s %s from the second host, listed there without digests", package, ver)

    try:
        with steps.step(TAG):
            _send_tag(target, release)
        state, detail = _send_files(target, release, gitlab_host, steps, replace)
    except (HostError, glab_cli.GlabError) as exc:
        state, detail = FAILED, clean(str(exc))
    return _result(target, release, state, done, detail)


def _result(target: Target, release: Release, state: str, *detail: str) -> Dict[str, str]:
    return {"package": release.package.name, "version": release.version, "tag": release.tag,
            "channel": target.remote, "state": state, "detail": "; ".join(filter(None, detail))}


def publish(target: Target, pinned: Sequence[PinnedRepo], gitlab_host: str, progress: StepProgress,
            picked: Sequence[str] = (), *, repair: bool = False) -> None:
    """Check every release again and send what is missing of the latest ones, or of the ``picked`` tags.

    With ``repair`` the picked releases are repaired (:func:`repair_one`) instead of sent.
    One result per such release that is not in sync.
    """
    error = None
    try:
        todo = [r for r in releases(target, pinned, gitlab_host)
                if r.state != IN_SYNC and (r.tag in picked if picked else r.latest)]
        labels = {r.tag: step_labels(r, repair=repair) for r in todo}
        progress.planned([plan_item(r.tag, f"{r.package.name} {r.version}", list(labels[r.tag].items())) for r in todo])
        for release in todo:
            progress.started(release.tag)
            steps = ItemSteps(progress, release.tag, labels[release.tag])
            result = (repair_one if repair else publish_one)(target, release, gitlab_host, steps)
            progress.close_item(release.tag)
            logger.info("ℹ️ packages: %s on the second host: %s (%s)", release.tag, result["state"], result["detail"])
            progress.record(result)
    except HostError as exc:
        error = str(exc)
        logger.warning("⚠️ packages: the publish stopped (%s)", error)
    except BaseException as exc:  # the progress must end, or the page waits on it for ever
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        forget()
        progress.finish(error)
