# Package sync

Package sync moves every repo that pins a versioned fleet package to a new release from one place, the **Packages** card on the Code tab. Each repo's own gate decides. Nothing running is touched, and nothing needs GitHub: a merge goes through GitLab (`glab`) or happens locally. The only package today is `fleet-ratchets`; the table in `src/package_sync/pins.py` lists them.

## The card

The **Packages** card, after Team mirrors and closed by default, reads only while it is open. Each row is one project folder and one package it pins: the pinned version, the latest release, a chip saying how far behind it is (patch, minor or major) or that it is current, and an **auto-merge** chip where it is on. A release source that does not answer shows **latest unknown** with the reason, never "current". A row whose last merged move ended at the version it pins now offers **Revert to** the version it came from.

**Sync packages** opens the plan: every row with what a run will do (already current; a patch or minor whose gate runs and then merges itself or waits for you; a major that waits for you whatever its gate says). One confirm starts the run on the server. The sheet then shows each finished repo with its result and reason and the repo in progress; it can be closed, and the run goes on. While a run is out the card's heading counts it (**Syncing 2 of 5**) and its button reopens the sheet. When it ends with the sheet closed, a toast gives the totals with **Report** to reopen it. A finished sheet keeps a summary naming the repos per result. Starting a run is passkey-gated, as a Team Mirror publish is: a run commits, installs, runs gates and pushes with this computer's git sign-in.

## Which repos

Every git folder under the projects folder whose requirements file holds a pin line such as:

```
fleet-ratchets @ https://github.com/ferraroroberto/project-scaffolding/releases/download/ratchets-v1.0.0/fleet_ratchets-1.0.0-py3-none-any.whl
```

The release list is the source repo's `ratchets-v<X.Y.Z>` tags, read with `git ls-remote`, so it works against any host or a local folder and needs no forge account. A computer with no route to GitHub sets `source` to a copy of the package source it can reach, and pins from it (a `git+https://...@ratchets-vX.Y.Z` pin line installs from the tag). The list keeps a source's answer for ten minutes; **Refresh** reads it again.

Each repo's settings come from the `[ratchets_update]` table of its `.fleet.toml`, the table project-scaffolding's update bot reads, so one reviewed switch decides both:

| Key | Default | Meaning |
|---|---|---|
| `auto_merge` | `false` | a passing patch or minor merges itself; a major never does |
| `requirements` | `requirements.txt` | the file holding the pin line |
| `source` | the package's own repo | where the release tags are read (a URL or a local folder) |
| `base` | the repo's default branch | the branch the move starts from and merges into |
| `gate` | see below | the gate command; `{python}` is the repo's `.venv` interpreter |
| `gate_timeout` | `3600` | seconds before the gate is reported unknown |

With no `gate` set, a repo with `scripts/verify-before-ship.ps1` runs that, and any other runs `{python} -m fleet_ratchets.run_ratchets`. A table that cannot be read leaves the row listed with auto-merge off and the reason.

## What a run does to one repo

The repos run one at a time, in the repo's own checkout:

1. **Preflight.** The checkout is clean (untracked files count), on its base branch, has no live session in it (the session host's list), and serves no running process (no process has its working folder or program inside it). Anything off skips the repo; a check that cannot be made (no session list, no process table) skips it too, never passes it.
2. **Branch.** `package-sync/<package>-v<version>` is cut off the base. A branch of that name already there is an earlier move waiting for you, and the repo is skipped.
3. **Pin.** The one pin line moves (the version in the tag and in the wheel name) and is committed. A commit that is refused (a hook, no git identity) leaves nothing behind: the requirements file is put back and the empty branch is removed.
4. **Install.** The pin is installed into the repo's own `.venv`.
5. **Gate.** Exit 0 passes; exit 3 or a timeout is unknown, never a pass; anything else fails, and the result names the first line of the gate's output that reports a failure (`FAIL` or `CONFIG ERROR`). The full output is kept in the runtime data root under `package-sync-logs/`.
6. **Merge.** A pass merges only where `auto_merge` is on and the move is a patch or a minor. A repo whose `origin` is on GitLab (gitlab.com or the host Settings > GitLab names) pushes the branch and merges through a merge request, read back the way [Team Mirror](team-mirror.md#where-it-publishes) does. Any other repo pushes the branch onto its base at `origin` (never forced) when it has one, then fast-forwards its local base. A pass that may not merge waits for you: a merge request on GitLab, else the kept branch.

Whatever the result, the checkout ends on its base branch, and a `.venv` left on the new version by a move that did not merge is put back to the base's pin. Production is main: there is no deploy, no restart, and a running service is never stopped; team members get the change by pulling through Lite.

## Results

| Case | Result | Branch |
|---|---|---|
| already on the target | current | none |
| dirty checkout, another branch, a live session, a running service, or a check that could not be made | skipped, with the reason | none |
| target version not among the source's releases | failed | none |
| the pin could not be committed | failed, nothing changed | none |
| install failed | failed | kept |
| gate failed | failed, naming the failing line | kept |
| gate exit 3 or timed out | unknown | kept |
| passing major, or auto-merge off | open: waits for you | kept (a merge request on GitLab) |
| passing patch or minor, auto-merge on | merged | removed |
| origin refused the push, or GitLab would not merge | open, with the refusal | kept |
| GitLab merge not confirmed | unknown | kept |
| a release source does not answer | unknown, not run, for every repo that reads that source; repos on another source go on, and a run with nothing left to run reports it stopped early | none |

## Revert

**Revert to** on a row runs the same steps for that repo alone, with the version its last merged move came from as the target. The journal is where that version is found, so a repo moved by hand has nothing to revert to.

## Journal and log

Every repo a run reaches adds one line to `package-sync-journal.jsonl` in the runtime data root: the run, the repo, the package, from and to, the kind, the result, the reason, the failing line, a merge request link and the branch. The webapp log carries one line per repo as well.
