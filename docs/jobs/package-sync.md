# Package sync

Package sync moves every repo that pins a versioned fleet package to a new release from one place, the **Packages** card on the Code tab. Each repo's own gate decides. A run restarts nothing without your tap (a merged runtime bump then [goes live on its own](#going-live)), and a merge goes through GitLab (`glab`), as a push to the repo's own `origin`, or happens locally. `gh` is asked only to close superseded pull requests of a repo that lives on GitHub. The table in `src/package_sync/pins.py` lists the packages:

| Package | Read by | Settings table | Running app |
|---|---|---|---|
| `fleet-ratchets` | the repo's gate only | `[ratchets_update]` | never looked at: no restart needed |
| `fleet-helpers` | the running app | `[helpers_update]` | a merged move offers a restart |

## The card

The **Packages** card, after Team mirrors and closed by default, reads only while it is open; **Refresh** (check for new versions) reads the release sources again. Its rows are in three groups by the forge of each repo's own `origin`, the same groups as Projects: **GitLab** (open), **GitHub** (folded) and **Other** (folded, for neither or no origin). Only a GitLab repo's packages are moved from here: a repo from another source gets its packages when it is pulled. The GitHub and Other groups show state alone, with no action: one row per project, each package under its name with **Up to date**, or a **Behind**, **Not pulled** or **Unknown** pill. The run, update, revert, retry and counts described below cover the GitLab group, and the API refuses a run or revert of any other repo. Each package has one line with its latest release, or why it could not be read. A package that no project on this computer pins keeps its line and says so: the rows come from this computer's own checkouts, so a computer with older checkouts can show fewer of them. The package lines sit under **Package sources**, marked with an icon. The repo rows are split into **In this update** and **Not in this update**, each heading counting its rows. Each row is one project folder and one package it uses: the version it is on and one chip (**up to date**, **behind: 1.0.1 to 1.1.0**, **local checkout behind origin** or **version unknown**), and the update bot's open merge request with a link. A release source that does not answer, or a pin newer than every release, shows **version unknown**, never up to date. After a run the row also says how it ended while that still describes it: **updated**, **gate failed** (with the failing checks and the fix hand-off below), **skipped:** and why, or not merged, failed or unknown and why. A row whose last merged move ended at the version it is on offers **Revert to** the version it came from.

Under each package, in every group, two lines say where its version comes from and what to do about its state (`src/package_sync/provenance.py`):

- **source**, by one owner rule, the forge of the repo's own `origin`: a repo owned on GitHub installs from the **GitHub release**, one owned on GitLab from the **GitLab package registry**. A second remote that only mirrors the repo changes nothing. Any other origin reads unknown. When the pin line itself names something else, the row says what it names; an `==` pin names no address, so it agrees with the GitLab package registry and reads **a package index** anywhere else. Then the file and line of the pin with its version, and the version in the repo's `.venv`, or why that could not be read;
- **To clear:** the next step for the row's state, such as bump the pin, pull this checkout, install the requirements, or restart its app to go live. A row with no such step says **nothing to clear**.

While a checkout's base is behind its `origin` (as last fetched; the card does not fetch), the row shows origin's pin and the one the checkout still has. If origin is already on the latest release the row reads **local checkout behind origin** (**Not pulled** outside the GitLab group) and is not part of an update; **Sync all** on the Projects card pulls it.

The merge requests come from the Board's GitLab cache, for projects of the GitLab group Settings names. One to a version the repo already pins, or is past, is superseded and not shown. When that cache is old, incomplete or unread, the row says why its merge request is unknown.

A row that is behind also has an update button (the up arrow). It asks once, then moves only that package in only that repo, through the same run, gate, merge, journal and sheet as a full update; a repo that pins both packages keeps the other pin. While a run is going the tap is refused with a message, never queued. In the API, `POST /api/package-sync/run` takes `{"pairs": [{"id", "package"}]}` for this, and refuses a pair it does not list.

**Update** (with the number of package moves it would make) opens the plan. The sheet has the same three sections as the card. A **move** is one package in one repo, so a repo pinning both counts twice. **In this update** holds the moves, in run order. **Not in this update** holds every other pin with its reason: already on the release, skipped, version unknown, or not part of this run (a revert or a retry). A move that the run skips drops out of the first section, and the progress count drops with it. The plan, the run and the report name each move the same way: repo, package, versions. A passing move of a release with a changelog entry merges, majors included; any other stays on its branch and changes nothing on the base.

One confirm starts the run on the server. The sheet shows each finished repo with its result and reason and the repo in progress, with the step it is on (cutting the branch, installing, running its gate, merging, putting its `.venv` back) and how long that step has run; it can be closed, and the run goes on. While a run is out the card's heading counts it (**Updating 2 of 5 moves**) and its button reopens the sheet. When it ends with the sheet closed, a toast gives the totals with **Report** to reopen it. The report's **In this update** section opens with totals for the moves and puts what needs you first: failed, unknown, not merged, then updated, whose totals are folded. Skipped and up-to-date pins are under **Not in this update** with their reasons. An unknown result also has a **Next:** line with the one thing to do about it. Starting a run is passkey-gated, as a Team Mirror publish is: a run commits, installs, runs gates and pushes with this computer's git sign-in.

## Which repos

Every git checkout under the projects folder (linked worktrees are left out) whose requirements file holds a pin line such as:

```
fleet-ratchets @ https://github.com/ferraroroberto/project-scaffolding/releases/download/ratchets-v1.0.0/fleet_ratchets-1.0.0-py3-none-any.whl
```

The release list is the source repo's `ratchets-v<X.Y.Z>` tags, read with `git ls-remote`, so it works against any host or a local folder and needs no forge account. A computer with no route to GitHub sets `source` to a copy of the package source it can reach, and pins from it (a `git+https://...@ratchets-vX.Y.Z` pin line installs from the tag). The list keeps a source's answer for ten minutes; **Refresh** reads it again.

or a registry pin, an exact version with an optional comment or environment marker:

```
fleet-ratchets==1.0.0
```

An `==` pin is installed by version from the package index this computer's pip configures (for the GitLab package registry, an `extra-index-url` in the pip configuration or `PIP_EXTRA_INDEX_URL`). A move of one fails before anything changes when pip has no index configured, and a version the index does not serve fails at the install step. A pin carrying a `--hash` is listed and skipped: moving the version alone would leave the hash wrong, so it is moved in the repo.

A pin line of any other form (a wheel committed in the repo, a version range) is not listed. Each repo's settings for a package come from that package's table in its `.fleet.toml`, the table project-scaffolding's update bot reads:

| Key | Default | Meaning |
|---|---|---|
| `requirements` | `requirements.txt` | the file holding the pin line |
| `source` | the package's own repo | where the release tags are read (a URL or a local folder) |
| `base` | the repo's default branch | the branch the move starts from and merges into |
| `restart_confirm` | `false` | `true`: a merged runtime bump is never restarted on its own |
| `gate` | see below | the gate command; `{python}` is the repo's `.venv` interpreter |
| `gate_timeout` | `3600` | seconds before the gate is reported unknown |

With no `gate` set, a repo with `scripts/verify-before-ship.ps1` runs that. Any other runs `{python} -m fleet_ratchets.run_ratchets` for `fleet-ratchets`, and is skipped for `fleet-helpers`, which the ratchets do not exercise. A table that cannot be read leaves the row listed with the reason, and a run skips the repo: its gate and base branch would be guesses.

## A second git host

When the package source's releases are made on one git host and a second host holds its own copy of the repo, that copy has neither the release tags nor the release files. Three settings in `config/webapp_config.json` ([config.md](../setup/config.md)) turn on the card's **Releases on** section: `release_checkout` (the package source's checkout on this computer), `release_source_remote` and `release_second_remote` (two git remotes of that checkout).

It is one setting for the whole computer, not one per package: it covers every package released from that source, and is saved on this computer only. A value left empty is detected (`src/package_sync/release_target.py`): the checkout is the one project folder holding the publisher (`ratchets_release.py`), the source remote is `origin`, and the second remote is the checkout's only remote besides the source. What was detected shows as detected, behind the info button beside the card's **Releases on** heading and in **Settings > Folders > Package releases**, where it can be changed; a save applies at once. When nothing or several fit, nothing is picked and the card reads unknown with the reason. A plain-words version is [package-releases.md](package-releases.md), also in Settings > Documents. Beside them, **glab** reads logged in, not logged in or unknown for the second remote's host (the GitLab host before one is picked), from `glab auth status` on glab's own login; no token is read or stored. Publish runs the checkout's own script, so only the PC itself or a tailnet client, with the passkey where one is set, may save these three. 

The section has one row for the latest release of each package and one for every version a listed project pins. Each names the channel it is checked on (the GitLab package registry, or git tags only where the host is not GitLab) and, for a missing or unknown release, what clears it:

| State | Meaning |
|---|---|
| in sync | the tag is on the second host at the same commit, and its registry holds every file with the SHA-256 the tag records |
| missing tag | the second host has no such tag |
| missing files | the tag is there, but a file is not, or has other bytes |
| different commit | the second host's tag points at another commit |
| unknown | it could not be established, with the reason: a host that did not answer, a tag that records no digests (only a new release can be checked), a registry that lists the files without their SHA-256, or a host that is not GitLab |

A check is kept for ten minutes; **Check** reads both hosts again. After the checkout is pulled, by its own pull button or **Sync all**, the page offers **Check releases**.

**Publish to** the second remote asks once, checks again and then, for the latest release of each package that has a missing tag or files: fetches the tag from the source remote, pushes it where it is missing (never forced), and runs the checkout's own publisher (`ratchets_release.py --publish`) from a temporary worktree of that tag, a dry run first. That publisher runs no gate. It rebuilds the files, compares them with the digests the tag records, uploads what is missing and reads each file back. While it runs, the section names the tag, the count, the step (pushing or checking the tag, publisher dry run, building, uploading and reading the files back) and how long that step has run. Each row shows its last result: only `published` means the host itself reports the recorded files. An older version a project pins is reported and has its own **Publish** button; the main one leaves it out. An existing tag that differs is never moved: one at another commit is skipped, and you settle it on the second host by hand. A publish and an update never run at the same time.

**Repair** is for a release whose files the registry lists without their SHA-256: nothing can confirm them, and GitLab refuses the same package version twice, so Publish leaves it alone. It is on that release's row, and on the main button while there is nothing to publish. One confirm names the package version. It refuses to start unless the code of the checkout's publisher is seen to send `sha256_digest` with its GitLab upload; otherwise pull the release checkout. The publisher's dry run comes first, so a release that cannot be rebuilt with the recorded digests loses nothing. Then that one package version is read again, deleted only if it is still listed without digests and only once, and confirmed gone; the files are sent and every digest is read back. Anything but a full match is not `published`. If the upload fails after the delete, the release reads missing files and **Publish** sends it again. The delete needs a `glab` sign-in with the Maintainer role on the second host's project.

Sign-in stays with the tools: git's credential helper, and `glab`'s own login or the environment the app was started with. The token location in Settings > GitLab and `GITLAB_TOKEN` in `.env` are not used here, so sign `glab` in to that host (`glab auth login --hostname <host>`). The release checkout needs its own `.venv`.

## What a run does to one repo

The repos run one at a time, in the repo's own checkout:

1. **Preflight.** The checkout is clean (untracked files count), on its base branch, and every live session in it (the session host's list) is idle: its turn ended with nothing running and no question, permission or plan waiting, as the Board reads it. A session mid-turn skips the repo as busy; try again. A check that cannot be made (no session list, an unknown turn state, no process table for a runtime package) skips it too, never passes it. A served app does not skip the repo.
2. **Settings, origin and earlier branches.** A repo whose settings table cannot be read is skipped. With an `origin`, the base is fetched. When the local base is behind it and origin already pins the target (or, on a move forward, a newer version), the repo is current and no branch is cut. Otherwise a base that is only behind is fast-forwarded (keeping any live file the incoming commits untrack); one with commits of its own, or an `origin` that cannot be fetched, skips the repo. A `package-sync/<package>-v<version>` branch from an earlier run is cut again when it holds only that run's pin commit, here and, on GitLab, at its `origin`; a branch with anything else on it is skipped, never overwritten.
3. **Pin.** The branch is cut off the base, the one pin line moves (the version in the tag and in the wheel name, or after `==`) and is committed. A commit that is refused (a hook, no git identity) leaves nothing behind: the requirements file is put back and the empty branch is removed.
4. **Install.** The pin is installed into the repo's own `.venv`.
5. **Gate.** Exit 0 passes; exit 3 or a timeout is unknown, never a pass, and runs once more (below); anything else fails, and the result names the first line of the gate's output that reports a failure (`FAIL` or `CONFIG ERROR`) and lists its failing checks (below). The full output is kept in the runtime data root under `package-sync-logs/`.
6. **Merge.** `merge_decision`, the fleet's one merge rule (the byte copy in `src/package_sync/_vendored/`, the same one the update bot uses), decides: the gate passed and the release's changelog has its entry, majors included. The entry is read from the release's tag; one that cannot be read is unknown and nothing merges. A repo whose `origin` is on GitLab (gitlab.com or the host Settings > GitLab names) pushes the branch and merges through a merge request, read back the way [Team Mirror](../setup/team-mirror.md#where-it-publishes) does; a merge request an earlier run left waiting for the same version is closed and its branch deleted first, never pushed over. Any other repo pushes the branch onto its base at `origin` (never forced) when it has one, then fast-forwards its local base. A checkout that someone moved while the gate ran (another branch or commit) is not merged, and a session mid-turn at merge time leaves the passing branch in place.
7. **Superseded merge requests.** Whatever the move's result, the update bot's open merge requests (pull requests where `origin` is on GitHub, through `gh`) to a version at or below the pin on that forge's base branch are closed, read back and given a "superseded by vX.Y.Z" comment, and their branches deleted (never by force-push). Only the bot's own branch names (`ratchets-bump/v<X.Y.Z>`, `helpers-bump/v<X.Y.Z>`), in the project itself and aimed at its base; on GitLab, in projects of the group Settings names. A close that could not be confirmed is reported unknown on the repo's result, never as closed. A revert closes none, and a repo on another forge is not looked at.

Whatever the result, the checkout ends on its base branch (unless someone switched it to a third branch, which is left alone), and a `.venv` left on the new version by a move that did not merge is put back to the base's pin. Production is main: there is no deploy, and a running service is never stopped by a run; team members get the change by pulling through Lite.

### An unknown gate

A gate that exits 3 or times out runs once more on the same branch, and a pass then merges as normal. The second run waits up to 10 minutes for the computer's CPU level (the page header's) to be normal, and does not happen when that level stays high or cannot be read, when the checkout changed, or when a session in it is mid-turn. A failed gate is an answer and is never run again. The second run's output is kept beside the first, with `-retry` in its name.

A result still unknown names its cause (the time limit and the stage it was in, or the gate's own last line that says what could not be established), whether the gate ran twice, and the next step.

### Retry skipped

When a run skipped anything, the report's button is **Retry skipped (N)**. It runs only those repo and package pairs and keeps the other results in the report. A repo whose session is mid-turn is taken once that turn ends; after 10 minutes with none becoming free, the rest are skipped again. It never moves a repo under a working session. It is passkey-gated.

## Going live

A merge moves the pin on the base and nothing else: the checkout, its `.venv` and the running app keep the old release. For a runtime package the card shows all three (the pin on the base, the release installed in the `.venv`, the commit the running app serves), in every forge group. A row is live only when each is read and agrees, and the app started after the install. Anything unread is **live unknown**, never up to date.

With **Go live automatically** on (the default), the canonical webapp checks every 15 minutes, whoever merged the bump. Only GitLab repos are acted on, as with a run: a repo from another source is shown as state. A GitLab repo that is behind goes through the run's preflight (clean checkout on its base, no session mid-turn), a guarded fast-forward, `pip install -r` into its `.venv`, then its own `tray.bat --restart`, which passes only when a new process serves the checkout's commit (`src.restart_check`, from `fleet-helpers`). The session host is never restarted from here.

| Case | What happens |
|---|---|
| dirty, off its base, diverged, or a session mid-turn | skipped with the reason, tried again at the next check |
| `restart_confirm = true` in the repo's `[helpers_update]` table | left to you |
| app not running | pulled and installed; nothing to restart |
| this app, a running app with no `tray.bat` or no declared port, or not on Windows | installed; you restart it |
| install failed, or the restart did not serve the new commit | not tried again for that pin; a restart also sends a web push (the **Job failed** switch) naming the bump |
| restarted and confirmed, yet still read as behind | not restarted again for that pin; the row keeps the reading |

The app's port and version path come from the repo's `.fleet.toml` (`[install.endpoint]`, else `port` and `/api/version`). Every attempt is journalled. A run started while a bump is going live is refused.

## Restart

With **Go live automatically** off, a merged move of a runtime package, where a Python process started from the checkout is running, says so on its result and offers **Restart…**:

- **This app** opens its own restart sheet: the app (default), the app and the session host, or neither.
- **Another repo with `tray.bat`** (Windows) asks once, installs its requirements into its `.venv`, then runs `tray.bat --restart`. A failed install refuses the restart. Cancel means not now.
- **Anything else** is named in the reason for you to restart yourself.

Restarting is passkey-gated. The offer lasts as long as the last run's report.

## A move to hand off

A failed row that kept its branch lists **Failing checks**, folded: the gate's own summary lines (check, rule, file and line, count, or a failing test's name), or the install's error. A finding's message is left out, since it can quote the file, and local paths are removed. A failure whose lines could not be read says **failure detail unknown**.

An unknown row that kept its branch offers the same two buttons; its prompt names the cause and the next step in place of the failing checks.

- **Copy fix prompt** puts a self-contained prompt on the clipboard: the repo, the kept branch, the version bump, the failing checks, and the ask to fix the code on that branch until the gate passes, never by growing a baseline, then merge.
- **Send to chief** files that prompt as a `bug` issue on the repo's GitLab project, one per bump (an open issue with the same title is used again), and publishes a `fix-filed` event to the chief mailbox so the chief queues it. It needs an `origin` under the GitLab group Settings names; otherwise it says so and files nothing. It is passkey-gated, and only the canonical webapp writes the mailbox; otherwise the toast says the chief was not told.

Both last as long as the last run's report.

## Results

| Case | Result | Branch |
|---|---|---|
| already on the target | current | none |
| origin already has the target and the local base is behind | current | none |
| local base behind origin and it could not be fast-forwarded, or `origin` could not be fetched | skipped, with the reason | none |
| dirty checkout, another branch, a session mid-turn, settings that cannot be read, a branch holding other work, or a check that could not be made | skipped, with the reason | none |
| `fleet-helpers` with no gate to exercise it | skipped | none |
| target version not among the source's releases | failed | none |
| the pin could not be committed | failed, nothing changed | none |
| install failed | failed | kept |
| gate failed | failed, naming the failing line | kept |
| gate exit 3 or timed out (twice, where a second run was safe), or the checkout changed while it ran | unknown, with the cause and the next step | kept |
| pin newer than every release | unknown, not moved | none |
| passed, but a session went mid-turn | not merged, with the reason | kept |
| passed, but the release has no changelog entry | not merged, with the reason | kept |
| passed, but the release's changelog entry could not be read | unknown, with the next step | kept |
| any other passing move whose release has its entry, majors included | updated (merged) | removed |
| origin refused the push, or GitLab would not merge | not merged, with the refusal | kept |
| GitLab merge not confirmed | unknown | kept |
| a release source does not answer | unknown, not run, for every repo that reads that source; repos on another source go on, and a run with nothing left to run reports it stopped early | none |

## Revert

**Revert to** on a row runs the same steps for that repo alone, with the version its last merged move came from as the target. The journal is where that version is found, so a repo moved by hand has nothing to revert to.

## Journal and log

Every repo a run reaches adds one line to `package-sync-journal.jsonl` in the runtime data root: the run, the repo, the package, from and to, the kind, the result, the reason, the failing line, a merge request link and the branch. The webapp log carries one line per repo as well.
