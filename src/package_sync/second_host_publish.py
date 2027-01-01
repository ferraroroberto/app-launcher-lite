"""Send the releases a second git host lacks: the tag, then the files, through the package source's publisher.

Unasked, only the latest release of each package is sent; an older pinned one goes only when the
owner picks its tag. Each release is checked again first. A missing tag is fetched from the source remote and pushed,
never forced; a tag that is there and points somewhere else is refused and left to the owner.
Then the checkout's own ``scripts/tools/ratchets_release.py --publish`` runs, a dry run first. It
rebuilds the files from the tag, compares them with the digests the tag records, uploads what is
missing and reads each file back. ``--publish`` alone runs no gate. It takes the version from its
candidate tree, so it is given a temporary worktree of the release's tag.

Credentials stay with git and ``glab``: the publisher gets this process's environment and nothing else.
"""

from __future__ import annotations

import logging
import re
import shutil
import tempfile
from functools import partial
from pathlib import Path
from typing import Callable, Dict, Sequence, Tuple

from src.installer import venv_python
from src.package_sync.move import Context, run_command
from src.package_sync.release_target import PUBLISHER
from src.package_sync.repos import PinnedRepo
from src.package_sync.second_host import (
    DIFFERENT_COMMIT,
    IN_SYNC,
    MISSING_FILES,
    MISSING_TAG,
    UNKNOWN,
    HostError,
    Release,
    Target,
    clean,
    forget,
    git,
    read_tags,
    releases,
)
from src.progress.run_tracker import RUNNING, RunProgress

logger = logging.getLogger(__name__)

#: The publish in flight, or the last one.
RUN = RunProgress()

#: It installs a build backend, builds and uploads; past this the result is unknown.
PUBLISH_TIMEOUT_S = 1800

DRY_RUN, REFUSED, FAILED, SKIPPED = "dry-run", "refused", "failed", "skipped"
_LINE = re.compile(r"^PUBLISH=(?P<state>\S+)(?: channel=(?P<channel>\S+) version=(?P<version>\S+))?(?: (?P<detail>.*))?$",
                   re.MULTILINE)


def running() -> bool:
    return (RUN.snapshot() or {}).get("state") == RUNNING


def _send_tag(target: Target, release: Release, say: Callable[[str], None]) -> str:
    """Bring the release's tag here and push it where it is missing; what was done, in words."""
    tag, source, ref = release.tag, release.source, f"refs/tags/{release.tag}"
    say("pushing the tag" if release.state == MISSING_TAG else "checking the tag")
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


def _send_files(target: Target, release: Release, say: Callable[[str], None]) -> Tuple[str, str]:
    """The publisher's dry run, then its real run, from a throwaway worktree of the release's tag."""
    if not (target.checkout / PUBLISHER).is_file():
        raise HostError("the release checkout has no publisher; pull it and try again")
    if not venv_python(target.checkout).is_file():
        raise HostError("the release checkout has no .venv to run its publisher with")
    work = Path(tempfile.mkdtemp(prefix="release-publish-"))
    tree = work / "tree"
    try:
        git(target, ["worktree", "add", "--detach", str(tree), f"refs/tags/{release.tag}"],
            "checking the release out")
        say("publisher dry run")
        state, detail = _publisher(target, release, tree, dry_run=True)
        if state != DRY_RUN:
            return (state if state == FAILED else UNKNOWN), f"dry run: {detail}"
        # One process does all three and answers at its end, so they are one step here.
        say("building, uploading and reading the files back")
        state, detail = _publisher(target, release, tree, dry_run=False)
        return (UNKNOWN if state == DRY_RUN else state), detail
    finally:
        try:
            git(target, ["worktree", "remove", "--force", str(tree)], "removing the release's worktree")
        except HostError as exc:
            logger.warning("⚠️ packages: %s", exc)
        shutil.rmtree(work, ignore_errors=True)


def publish_one(target: Target, release: Release, say: Callable[[str], None] = lambda step: None) -> Dict[str, str]:
    """Send one release; its result, where only ``published`` means the host reports the recorded files."""
    state, detail, sent = UNKNOWN, release.why, ""
    if release.state == DIFFERENT_COMMIT:
        state, detail = SKIPPED, release.why
    elif release.state == MISSING_FILES and release.there != release.source:
        state, detail = REFUSED, f"{target.remote} has its own tag for this commit; an existing tag is never moved"
    elif release.state in (MISSING_TAG, MISSING_FILES):
        try:
            sent = _send_tag(target, release, say)
            state, detail = _send_files(target, release, say)
        except HostError as exc:
            state, detail = FAILED, str(exc)
    return {"package": release.package.name, "version": release.version, "tag": release.tag,
            "channel": target.remote, "state": state, "detail": "; ".join(filter(None, (sent, detail)))}


def publish(target: Target, pinned: Sequence[PinnedRepo], gitlab_host: str, progress: RunProgress,
            picked: Sequence[str] = ()) -> None:
    """Check every release again and send what is missing of the latest ones, or of the ``picked`` tags.

    One result per such release that is not in sync.
    """
    error = None
    try:
        todo = [r for r in releases(target, pinned, gitlab_host)
                if r.state != IN_SYNC and (r.tag in picked if picked else r.latest)]
        progress.counted(len(todo))
        for release in todo:
            progress.started(release.tag)
            result = publish_one(target, release, partial(progress.started, release.tag))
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
