"""What `chief_ops.py merge` asks of the proof judge before a merge request may merge.

The description's `VISUAL_PROOF=` line says whether there is a page to judge: no
line, or `n/a`, needs none. Otherwise the page is read where the merge request's
branch is checked out (its worktree, else the primary's `.proof/`) together with
the judge's record of it (`judge.evaluate`). A page the line declares and this PC
does not hold is `unknown`, which does not merge.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

import git_run
import worktree_residue

from ui_proof import judge, proof, store

# States `ui_proof build` only declares once it has written the page.
_HAS_PAGE = (proof.FRESH, proof.STALE, proof.FAILING)
NO_PAGE = "no_page"


def _branch_trees(checkout: Path, branch: str) -> Optional[List[Path]]:
    """The worktrees of `checkout`'s repo that have `branch` checked out; `None` when git could not say."""
    res = git_run.run_git(["-C", str(checkout), "worktree", "list", "--porcelain"], timeout=30)
    if res.returncode != 0:
        return None
    return [Path(e.path) for e in worktree_residue.parse_all_worktrees(res.stdout) if e.branch == branch]


def read(checkout: Path, branch: str, mr: int, state: str) -> Optional[judge.Reading]:
    """The judge's reading for a merge request declaring `VISUAL_PROOF=<state>`; `None` when it needs none."""
    if state in ("", proof.NOT_APPLICABLE):
        return None
    trees = _branch_trees(checkout, branch) if checkout.is_dir() else None
    primary = store.primary_root(checkout) if trees is not None else None
    if primary is None:
        return judge.unreadable(f"git could not read the checkout at {checkout}")
    for root in [*(tree / store.DIR_NAME for tree in trees), primary]:
        folder = root / str(mr)
        if (folder / store.PAGE_NAME).is_file():
            return judge.evaluate(folder)
    if state in _HAS_PAGE:
        return judge.unreadable(f"the description declares VISUAL_PROOF={state} and no .proof/{mr}/index.html "
                                "is on this PC; `ui_proof build` it again")
    return judge.Reading(NO_PAGE, lines=[f"JUDGE={NO_PAGE}",
                                         f"JUDGE_REASON=VISUAL_PROOF={state} and no proof page to judge"])
