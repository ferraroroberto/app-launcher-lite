---
name: issue-finish
description: Finish the current issue branch — confirm acceptance, update docs, run the verification gate, push, open a merge request that closes the issue, merge when the pipeline passes, and clean up. Use "/issue-finish" on a feature branch; pairs with /issue-start.
---

# issue-finish (lite, GitLab)

**Goal:** Take the current feature branch from "code done" to "merged, branch
deleted, issue closed, back on an updated default branch".

## Preconditions

- On a `<type>/<N>-<slug>` branch (not the default branch) — else stop.
- Parse `<N>` from the branch name; `glab issue view <N>` to reload the
  acceptance checklist.

## Steps

### 1. Acceptance + docs

- Walk the issue's acceptance checkboxes against the actual diff; anything
  unmet → report and stop.
- Update `README.md` if usage, config, or output changed.

### 2. Verification gate

Run the project's declared gate (README/AGENTS.md — e.g. tests + lint +
byte-compile) through the evidence helper:
`python <base-dir>/../_lib/gate_evidence.py run --label gate --repo . -- <gate command>`.
It binds the result to the tree and marks the gate in flight, so a
chief-dispatched lane is never compacted mid-gate. Red gate → stop and
report; never ship on red.

### 2b. E2e leg (delegated to `/e2e`)

Run the `/e2e` skill — the evaluation is mandatory before any MR, the
execution proportionate: it routes the branch diff to a tier
(`skip`/`static`/`full`, fail-safe `full`), runs the routed slice, and keeps
the suite right-sized. If the gate above already ran that slice, `/e2e`
carries the result. A red slice stops the finish like a red gate; the tier +
reason go in the final report even when the answer is `skip` or `n/a`.

### 2c. Visual proof: the after capture

Only when the diff changes something a person sees (a screen, a page, a style,
on-screen text). Screenshot each changed state of the running branch into a
folder outside the checkout, then stage them:

```
python <base-dir>/../_lib/ui_proof capture-after . --image "<state>:<viewport>-<theme>=<png>"
```

Repeat `--image` per screenshot (`board.done:phone-light=<png>`), or pass
`--manifest <path>` for a layout-lint capture manifest. Capture last: an edit
after this step makes the proof `stale`.

### 3. Commit + push

Conventional message (`<type>: <subject>`, ≤72-char first line, body bullets
explaining *why*). Then:

```
git push -u origin HEAD
```

### 4. Merge request

```
python <base-dir>/../_lib/chief_ops.py mr-create <N>
python <base-dir>/../_lib/ui_proof build . --mr <MR> --issue <N> --title "<subject>" --criterion "<state>=<what changed>"
python <base-dir>/../_lib/chief_ops.py merge <repo>#<N> --branch <branch> [--ask]
```

**`ui_proof build`** runs once `mr-create` has printed the request's URL; `<MR>`
is the number at its end. It writes the report the Board's Done lane links and
sets one `VISUAL_PROOF=<state>` line in the request's description. Give one
`--criterion` per acceptance criterion that shows on screen, and
`--no-visual "<criterion>"` for one that does not. A diff nobody can see takes
`build . --mr <MR> --no-ui` instead. `fresh` and `n/a` are the clean states;
for `stale`, `failing`, `missing` or `unknown`, fix what its output names and
re-run when you can (a `stale` one needs a new capture), else report the state.
The state alone blocks nothing. Report its `VISUAL_PROOF=` and `MR_LINE=` lines.
A report holds real screenshots: it stays on this PC, so keep it and its images
out of the commit, the request and the issue.

**`ui_proof judge`** runs after every `build` that wrote a page: a fresh model
reads it against the issue, which takes minutes, so wait for it in this turn.
`merge` refuses a page with no verdict or an open doubt. On `JUDGE=doubt`, fix
each `DOUBT=` in this branch, commit, push, capture `after` again, `build` and
judge again. A false positive needs a measurement, not an argument:
`judge . --mr <MR> --dispute "<computed-style or geometry check>"`; never wait
on the owner. After the third doubt round `merge` passes it as
`doubt-unresolved`. Report each doubt, what changed for it and the final
`JUDGE=` line in your final report (`not_judged` as itself, never as passed).
A doubt quotes the screen, so it stays out of the request and the issue.

`mr-create` runs `glab mr create --fill --yes` with stdin closed and a kill
timeout, so it cannot wait on a prompt nobody reads. It prints `MR=created
url=...` (the branch must already be pushed, step 3) or stops on `MR=failed`,
`MR=timeout` (glab gave no answer and was killed; check `glab mr view` before
retrying) or `MR=unknown reason=...`. Never run bare `glab mr create` in a
lane. `Closes #<N>` in the MR description auto-closes the issue on merge to the
default branch. The `merge` verb asks GitLab to merge as soon as the pipeline
passes (a project with no pipeline merges at once) and reads the state back:
`MERGE=merged` → land; `MERGE=queued` → wait for the pipeline, then re-run the
verb until it says `merged` or `refused`; `MERGE=refused reason=...` → stop and
report the reason. The verb itself waits out a merge status that is still settling
(`checking`, `preparing`, `unchecked`, and the `405` GitLab gives a request that is
not yet mergeable) for up to ten minutes, so run it with a shell timeout above that
and never end your turn on such a status: it is not a refusal, and nothing wakes a
lane parked on it. Report blocked only on its `MERGE=refused`, whose reason names a
settled status (`conflict`, a failing pipeline, a missing approval) or says the
status was still settling after the wait; `MERGE=unknown` → stop, glab could not answer. In a
chief-dispatched session pass `--ask`, so a refusal also becomes a question on
the chief's Board (`MERGE_ASKED=`).

### 5. Land

If step 4 built a report, publish it first, while this checkout still holds it:
`python <base-dir>/../_lib/ui_proof build . --mr <MR> --sha <sha>`, where `<sha>`
is `squash_commit_sha` (or `merge_commit_sha`) from
`glab mr view <MR> --output json`. It stamps the report and copies it into the
primary checkout's `.proof/`, where the Board reads it. Report its `PUBLISHED=`
line; `PUBLISHED=none` in a linked worktree means: keep the worktree and say why.

First ask which checkout this is, from the checkout you are finishing:
`python <base-dir>/../_lib/worktree_claim.py mode <repo>` prints `primary`, `worktree` or
`UNKNOWN reason=...` (stop; never guess).

**Linked worktree** (`<repo>-wt-<N>`): never check out the default branch here.
`cd` to the primary repo path, then remove the worktree (the helper strips the
`.venv` junction before `git worktree remove`) and land the primary:

```
python <base-dir>/../_lib/worktree_claim.py remove-worktree <repo>-wt-<N>
python <base-dir>/../_lib/worktree_claim.py land-primary <repo> <N>
```

Report its one `PRIMARY=` line: `PRIMARY=live` means the merge is live
locally; `PRIMARY=stale reason=...` means it is not, so say so plainly.

**Primary checkout:** guard before switching:
`python <base-dir>/../_lib/worktree_claim.py assert-owner <repo> <N>`. `ASSERT_OWNER=refuse`
→ stop and report. On a pass, land with the steps below, but fast-forward through
`python <base-dir>/../_lib/untrack_guard.py fast-forward .` instead of `git pull --ff-only`,
then `python <base-dir>/../_lib/worktree_claim.py release <repo>` and confirm
`python <base-dir>/../_lib/worktree_claim.py status <repo>` prints `CLAIM=free`.

Either way, clear the Board marker:
`python <base-dir>/../_lib/active_issue.py remove <checkout> <N>`.


Resolve the default branch rather than guessing it — `git symbolic-ref --short
refs/remotes/origin/HEAD` prints `origin/<branch>`; check out the part after
`origin/` (fallback `git checkout main || git checkout master`). **Never write
`2>nul`**: it's cmd.exe-only, and a POSIX shell (Git Bash) treats `nul` as a
filename and leaves an untracked `nul` behind that blocks the next run's
dirty-tree check.

```
git symbolic-ref --short refs/remotes/origin/HEAD
git checkout <default-branch>
git pull --ff-only
git branch -d <branch>
git fetch --prune
```

Confirm the MR merged and the issue closed (`glab issue view <N>` shows
closed). Report the MR URL and the one-line outcome.

### 6. Owner check

After the issue closed, ask whether the owner has to try it:

```
python <base-dir>/../_lib/owner_check/cli.py finish <repo>#<N> --pr <MR> --verified yes|scheduled|no [--gap <class>:<criterion>] --try "<what the owner does>" --run "<where>: <exact command, URL or screen>" --expect "<what success looks like>"
```

- `--verified yes`: the repro or the acceptance re-ran and passed in this run.
  `scheduled`: all of it did except a criterion only a later scheduled run
  shows. `no`: one `--gap` per criterion no session can prove, class `device`,
  `owner-account`, `physical`, `third-party`, `input-device`,
  `desktop-session` or `second-machine`. Prove the rest first.
- `--run` is what the owner copies: repeat it, one per step, `<where>` one of
  `terminal`, `elevated`, `browser`, `phone`, `screen`. `--expect` is what they
  see when it worked.
- Teammates can read the note: no secret or config value and no drive-letter
  path (write `<root>` for the projects folder, `%USERPROFILE%` for the user
  profile). Never invent a command: give only a step you can state exactly.

Exit 2 → fix what its `reason=` names and re-run. Report the `OWNER_CHECK=`
line as printed; `unknown` is its own state, never `none`.
