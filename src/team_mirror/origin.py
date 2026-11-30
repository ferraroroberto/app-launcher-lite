"""Where an app's local copy stands against its own origin, and the pull the Publish sheet offers.

A preview and a publish call :func:`check` before they read the personal main.
Its fetch brings the app folder's ``origin/main`` up to date, so the snapshot
is never built from the origin as it stood at the last pull, and the counts say
whether the checkout itself lags. A fetch or a comparison that fails is
:data:`UNKNOWN`, never :data:`CURRENT`. :func:`pull` is the one write to the
checkout: ``src.git_upstream``'s guarded fast-forward, which refuses a dirty
tree, another branch or local commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from src import git_upstream
from src.git_utils import run_git_proc
from src.team_mirror import snapshot

CURRENT, BEHIND, UNKNOWN = "current", "behind", "unknown"
NO_ORIGIN = "no_origin"  # a folder with no origin has nothing to lag

_TRACKING = "refs/remotes/origin/"


@dataclass(frozen=True)
class Origin:
    state: str
    behind: int = 0  # with UNKNOWN, what the refs of an earlier fetch already show
    can_pull: bool = False
    reason: str = ""  # UNKNOWN only, in the sheet's words

    def as_dict(self) -> Dict[str, Any]:
        return {"state": self.state, "behind": self.behind, "can_pull": self.can_pull, "reason": self.reason}


def _has_origin(project_dir: Path) -> Optional[bool]:
    """None when git did not answer, which is not the same as having no origin."""
    proc = run_git_proc(project_dir, ["remote"], timeout=snapshot.LOCAL_TIMEOUT)
    if proc is None or proc.returncode != 0:
        return None
    return "origin" in proc.stdout.split()


def _default_branch(project_dir: Path) -> Optional[str]:
    """The branch whose origin copy a publish reads; None when it reads no origin branch."""
    try:
        ref = snapshot.personal_ref(project_dir)
    except snapshot.SnapshotError:
        return None
    return ref[len(_TRACKING):] if ref.startswith(_TRACKING) else None


def check(project_dir: Path) -> Origin:
    """Fetch the app folder's origin, then compare its local main with it."""
    has = _has_origin(project_dir)
    if has is None:
        return Origin(UNKNOWN, reason="git did not answer")
    if not has:
        return Origin(NO_ORIGIN)
    fetched = git_upstream.fetch(project_dir).ok
    branch = _default_branch(project_dir)
    upstream = git_upstream.upstream_state(project_dir, branch) if branch else None
    if not fetched:
        return Origin(UNKNOWN, behind=upstream.behind if upstream else 0, reason="its origin could not be fetched")
    if upstream is None or upstream.state == git_upstream.UNKNOWN:
        return Origin(UNKNOWN, reason="there is no local main to compare with its origin")
    if not upstream.behind:
        return Origin(CURRENT)
    can_pull = not upstream.ahead and git_upstream.checkout_blocker(project_dir, branch) is None
    return Origin(BEHIND, behind=upstream.behind, can_pull=can_pull)


def pull(project_dir: Path) -> git_upstream.SyncOutcome:
    """Fetch, then fast-forward the checkout only if it is clean, on its main and only behind."""
    return git_upstream.sync_repo(project_dir, _default_branch(project_dir))
