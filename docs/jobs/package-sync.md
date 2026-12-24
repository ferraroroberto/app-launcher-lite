# Package sync

Package sync moves every repo that pins a versioned fleet package to a new release from one place, the **Packages** card on the Code tab. Each repo's own gate decides. Nothing restarts without your tap, and nothing needs GitHub: a merge goes through GitLab (`glab`) or happens locally. The table in `src/package_sync/pins.py` lists the packages:

| Package | Read by | Settings table | Running app |
|---|---|---|---|
| `fleet-ratchets` | the repo's gate only | `[ratchets_update]` | never looked at: no restart needed |
| `fleet-helpers` | the running app | `[helpers_update]` | a merged move offers a restart |

## The card

The **Packages** card, after Team mirrors and closed by default, reads only while it is open. Each row is one project folder and one package it pins: the pinned version, the latest release, and a chip saying how far behind it is (patch, minor or major) or that it is current. A row that is behind also says who merges its move: **merges itself** (auto-merge is on and it is a patch or a minor, with an **auto-merge** chip) or **needs your OK**. An up-to-date row says neither. A release source that does not answer shows **latest unknown** with the reason, never "current", and a pin newer than every release shows **version unknown**. A row whose last merged move ended at the version it pins now offers **Revert to** the version it came from.

Two buttons open the plan, every row with what a run will do:

- **Sync packages** merges a passing patch or minor where auto-merge is on; every other pass waits for you.
- **Update all** merges every passing move, majors included, whatever the repo's auto-merge says: its confirm is your OK for all of them. It is off when nothing is behind.

One confirm starts the run on the server. The sheet then shows each finished repo with its result and reason and the repo in progress; it can be closed, and the run goes on. While a run is out the card's heading counts it (**Syncing 2 of 5**) and its button reopens the sheet. When it ends with the sheet closed, a toast gives the totals with **Report** to reopen it. A finished sheet keeps a summary naming the repos per result. Starting a run is passkey-gated, as a Team Mirror publish is: a run commits, installs, runs gates and pushes with this computer's git sign-in.

## Which repos

Every git folder under the projects folder whose requirements file holds a pin line such as:

```
fleet-ratchets @ https://github.com/ferraroroberto/project-scaffolding/releases/download/ratchets-v1.0.0/fleet_ratchets-1.0.0-py3-none-any.whl
```

The release list is the source repo's `ratchets-v<X.Y.Z>` tags, read with `git ls-remote`, so it works against any host or a local folder and needs no forge account. A computer with no route to GitHub sets `source` to a copy of the package source it can reach, and pins from it (a `git+https://...@ratchets-vX.Y.Z` pin line installs from the tag). The list keeps a source's answer for ten minutes; **Refresh** reads it again.

A pin line that names no release tag (a wheel committed in the repo) is not listed. Each repo's settings for a package come from that package's table in its `.fleet.toml`, the table project-scaffolding's update bot reads, so one reviewed switch decides both:

| Key | Default | Meaning |
|---|---|---|
| `auto_merge` | `false` | a passing patch or minor merges itself; a major only under **Update all** |
| `requirements` | `requirements.txt` | the file holding the pin line |
| `source` | the package's own repo | where the release tags are read (a URL or a local folder) |
| `base` | the repo's default branch | the branch the move starts from and merges into |
| `gate` | see below | the gate command; `{python}` is the repo's `.venv` interpreter |
| `gate_timeout` | `3600` | seconds before the gate is reported unknown |

With no `gate` set, a repo with `scripts/verify-before-ship.ps1` runs that. Any other runs `{python} -m fleet_ratchets.run_ratchets` for `fleet-ratchets`, and is skipped for `fleet-helpers`, which the ratchets do not exercise. A table that cannot be read leaves the row listed with auto-merge off and the reason.

## What a run does to one repo

The repos run one at a time, in the repo's own checkout:

1. **Preflight.** The checkout is clean (untracked files count), on its base branch, and every live session in it (the session host's list) is idle: its turn ended with nothing running and no question, permission or plan waiting, as the Board reads it. A session mid-turn skips the repo as busy; try again. A check that cannot be made (no session list, an unknown turn state, no process table for a runtime package) skips it too, never passes it. A served app does not skip the repo.
2. **Branch.** `package-sync/<package>-v<version>` is cut off the base. A branch of that name already there is an earlier move waiting for you, and the repo is skipped. **Update all** cuts that branch again when it holds only the pin commit, here and on its `origin`; a branch with anything else on it is skipped, never overwritten.
3. **Pin.** The one pin line moves (the version in the tag and in the wheel name) and is committed. A commit that is refused (a hook, no git identity) leaves nothing behind: the requirements file is put back and the empty branch is removed.
4. **Install.** The pin is installed into the repo's own `.venv`.
5. **Gate.** Exit 0 passes; exit 3 or a timeout is unknown, never a pass; anything else fails, and the result names the first line of the gate's output that reports a failure (`FAIL` or `CONFIG ERROR`) and lists its failing checks (below). The full output is kept in the runtime data root under `package-sync-logs/`.
6. **Merge.** A pass merges only where `auto_merge` is on and the move is a patch or a minor, or under **Update all** for every move of a repo whose settings could be read. A repo whose `origin` is on GitLab (gitlab.com or the host Settings > GitLab names) pushes the branch and merges through a merge request, read back the way [Team Mirror](../setup/team-mirror.md#where-it-publishes) does; a merge request an earlier run left waiting for the same version is closed and its branch deleted first, never pushed over. Any other repo pushes the branch onto its base at `origin` (never forced) when it has one, then fast-forwards its local base. A pass that may not merge waits for you: a merge request on GitLab, else the kept branch. A checkout that someone moved while the gate ran (another branch or commit) is not merged, and a session mid-turn at merge time leaves the passing branch for you.
7. **Superseded merge requests.** Whatever the move's result, the update bot's open merge requests to a version at or below the pin on GitLab's base branch are closed, read back and given a "superseded by vX.Y.Z" comment, and their branches deleted (never by force-push). Only the bot's own branch names (`ratchets-bump/v<X.Y.Z>`, `helpers-bump/v<X.Y.Z>`), in the project itself and aimed at its base, in projects of the GitLab group Settings names. A close that could not be confirmed is reported unknown on the repo's result, never as closed. A revert closes none, and a repo on another forge is not looked at.

Whatever the result, the checkout ends on its base branch (unless someone switched it to a third branch, which is left alone), and a `.venv` left on the new version by a move that did not merge is put back to the base's pin. Production is main: there is no deploy, and a running service is never stopped by a run; team members get the change by pulling through Lite.

## Restart

A merged move of a runtime package, where a Python process started from the checkout is running, says so on its result and offers **Restart…**:

- **This app** opens its own restart sheet: the app (default), the app and the session host, or neither.
- **Another repo with `tray.bat`** (Windows) asks once, installs its requirements into its `.venv`, then runs `tray.bat --restart`. A failed install refuses the restart. Cancel means not now.
- **Anything else** is named in the reason for you to restart yourself.

Restarting is passkey-gated. The offer lasts as long as the last run's report.

## A failed move

A failed row that kept its branch lists **Failing checks**, folded: the gate's own summary lines (check, rule, file and line, count, or a failing test's name), or the install's error. A finding's message is left out, since it can quote the file, and local paths are removed. A failure whose lines could not be read says **failure detail unknown**.

- **Copy fix prompt** puts a self-contained prompt on the clipboard: the repo, the kept branch, the version bump, the failing checks, and the ask to fix the code on that branch until the gate passes, never by growing a baseline, then merge.
- **Send to chief** files that prompt as a `bug` issue on the repo's GitLab project, one per bump (an open issue with the same title is used again), and publishes a `fix-filed` event to the chief mailbox so the chief queues it. It needs an `origin` under the GitLab group Settings names; otherwise it says so and files nothing. It is passkey-gated, and only the canonical webapp writes the mailbox; otherwise the toast says the chief was not told.

Both last as long as the last run's report.

## Results

| Case | Result | Branch |
|---|---|---|
| already on the target | current | none |
| dirty checkout, another branch, a session mid-turn, or a check that could not be made | skipped, with the reason | none |
| `fleet-helpers` with no gate to exercise it | skipped | none |
| the checkout changed while the gate ran | unknown, not merged | kept |
| target version not among the source's releases | failed | none |
| the pin could not be committed | failed, nothing changed | none |
| install failed | failed | kept |
| gate failed | failed, naming the failing line | kept |
| gate exit 3 or timed out | unknown | kept |
| pin newer than every release | unknown, not moved | none |
| passing major or auto-merge off, under Sync packages | open: needs your OK | kept (a merge request on GitLab) |
| settings unreadable | open: needs your OK | kept (a merge request on GitLab) |
| passing patch or minor, auto-merge on | merged | removed |
| passing move under Update all, majors included | merged | removed |
| origin refused the push, or GitLab would not merge | open, with the refusal | kept |
| GitLab merge not confirmed | unknown | kept |
| a release source does not answer | unknown, not run, for every repo that reads that source; repos on another source go on, and a run with nothing left to run reports it stopped early | none |

## Revert

**Revert to** on a row runs the same steps for that repo alone, with the version its last merged move came from as the target. The journal is where that version is found, so a repo moved by hand has nothing to revert to.

## Journal and log

Every repo a run reaches adds one line to `package-sync-journal.jsonl` in the runtime data root: the run, the repo, the package, from and to, the kind, the result, the reason, the failing line, a merge request link and the branch. The webapp log carries one line per repo as well.
