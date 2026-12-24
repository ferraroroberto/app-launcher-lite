# Team Mirror

Team Mirror publishes an app from its personal repo to a team repo as one clean snapshot commit, whenever the owner presses Publish. Ten personal commits in a day become one team commit. The team repo never sees a personal commit, name or address, and nothing flows back from the team repo.

## The card

The **Team mirrors** card on the Code tab, after Projects and closed by default, lists every git project under the projects folder with its state and reads only while it is open. It opens at once: every row shows its last saved state and how long ago that was checked, then the rows that are due are checked one by one. Each linked row has its own refresh, and **Refresh** on the card checks them all. A row with no link opens **Link team repo**: the team URL, the branch, leave-out paths one per line, the commit author read from this computer's git config, and **Test access**. A git config read that does not answer (15 seconds allowed for each value) is shown as **could not read git identity** with the reason, never as an unset author; Publish stays off until a later read succeeds. A linked row opens **Publish**: the files that change, the scan result (with **Publish anyway** when it found something), any team-side commits with a switch to replace them, the editable PR text and a **Merge after opening the PR** switch that turns the button into **Open PR only**. While the preview runs, the sheet names the step it is in. A line under a disabled button says every reason it is off, which holds for both of its labels. Once a publish has merged or opened its request, the button turns into **Close**, so the sheet ends where the thumb already is; a failed publish leaves the publish button for another try. A linked row's kebab reopens the link to edit or remove it. **Publish all** takes every linked app last found behind, team changes or not. It opens one confirmation listing each app's planned action (the commits to publish, and the team changes that will be replaced, said plainly because they are other people's commits) with a single **Publish all** confirm. The apps then run one at a time, each checked again, then published and merged with its team changes replaced, while the same sheet shows each app's step (waiting, checking, publishing) and its result (merged, up to date, request open, skipped or failed, with the reason). A failure does not stop the run. A transport error (the remote end hung up, a reset connection, an early EOF or a git timeout) is tried once more after the other apps have run, the row saying **retrying** until then; it ends saying it was retried and published, or that it failed twice, with both reasons. Any other failure, a forge step included, is not retried. The sheet can be closed mid-run; the card's button then counts the run and reopens the sheet, and the totals arrive as a toast. At the end the sheet keeps a summary naming the apps per result and a blue **Close**, which reads the list again. A tap with nothing to run says why in one line (up to date, still checking, could not be checked).

The rows are grouped by whether they are linked, then by the forge of the project's own `origin` remote: **Linked · GitLab**, **Linked · GitHub**, **Not linked · GitLab**, **Not linked · GitHub**, each A to Z, and a block with no rows has no heading. GitLab means gitlab.com or the host Settings > GitLab names; GitHub means github.com. A project with another host, a local path, no `origin` or an unreadable git config is under **Other**, last in its linked or unlinked group, so a source that was not established is never shown as either forge. The remote is read from the checkout's git config with no `git` run and no network call, so an SSH host alias or an `insteadOf` rewrite reads as Other. **Publish all** runs the apps in this order.

## What a publish does

1. Lite first fetches the app folder's own `origin`, then fetches the personal main and the team main into a scratch repo it owns under the runtime data root; nothing is checked out there. The personal main is the remote-tracking `origin/main` when there is one, so an unpushed local commit is never published, and the fetch before it means the snapshot is never built from the origin as it stood at the last pull. A publish checks out and commits nothing in the app folder; only [the pull](#a-copy-behind-its-origin) the owner taps does.
2. It lays out the personal main's tree in the scratch index, removes the link's leave-out paths, and writes that tree. Files git ignores (`.env`, local config, the venv) are never in a commit tree, so they cannot be published. `LICENSE` is a [leave-out path by default](#leave-out-paths).
3. The privacy scan reads every file of that tree, from the same git blobs a push sends, plus the PR title and text. A match stops the publish and names the file, line and rule, unless the owner chose [Publish anyway](#publish-anyway).
4. If the team main has commits this computer did not publish, the publish stops and lists them until the owner confirms a second time, because publishing makes the team copy identical to the personal main again. A first publish onto a seeded team repo asks the same way.
5. Lite commits the tree with the team main as its only parent, author and committer both this computer's global git identity, and pushes it. A push is never forced, so a team main that moved in between refuses the push.
6. It records two things in `team-mirror-state.json` in the runtime data root. The personal commit it sent is recorded once the push and any request are made, merged or not, so the next [PR text](#pr-text) covers only what changed since. The pushed commit and its tree are kept with it, for the last 20 pushes. The published personal commit and the resulting team commit are recorded when Lite sees the merge, or when a later check finds a team-main commit that is one of those pushes, merged one, or carries one's tree (a request the owner merged by hand on the forge), so the next team-side check knows where the mirror left off.

## A copy behind its origin

A preview and a publish compare the app folder's local main with its origin after fetching it:

| The local copy | The Publish sheet |
|---|---|
| behind | "Your copy of `<app>` is N commits behind its origin. Pull it, then preview again." |
| behind, clean, on its main, no commits of its own | the same line, with **Pull and preview again** |
| level or ahead | nothing |
| its origin could not be fetched, or there is nothing to compare | whether the copy is current is unknown, with the reason, never "up to date" |

A folder with no `origin` has nothing to lag and shows nothing. The preview itself is already built from the fetched `origin/main`, so the line is about the checkout. While the copy is behind, the sheet does not offer [Publish anyway](#publish-anyway): pull, preview again, and judge what is left. A publish with nothing to publish whose origin could not be fetched is reported as unknown, and **Publish all** counts it as skipped.

**Pull and preview again** is Sync all's fast-forward (`src/git_upstream/`): it fetches, refuses a dirty tree (untracked files count), another branch or local commits, and only ever runs `git merge --ff-only`, keeping any live file the incoming commits untrack. It never merges, rebases, stashes or resets. A refusal is shown on the line with its reason.

The Mirrors list does not fetch the app folder's origin ([Status](#status)); its rows compare the `origin/main` the folder already has.

## Leave-out paths

A link's leave-out paths are repo paths that never reach the team repo; a folder takes everything under it. The privacy scan never reads them, Up to date ignores them in the personal repo, and a team repo that holds one has it deleted by the next publish. The Publish sheet names them on its **Left out** line.

`LICENSE` at the repo root is left out by default, because a personal repo's licence names its owner and must not be pushed to a team repo. A new link starts with it in the Link sheet, and a saved link that has not been given it yet gets it when loaded, after its own paths. To publish a project's `LICENSE`, delete that line in the Link sheet and save: the removal is kept. Only the exact name `LICENSE` is covered, so a `LICENSE.md` or `LICENSE.txt` needs a line of its own.

## Where it publishes

The team URL's host picks the route:

| Team URL | Publish and merge | Open PR only |
|---|---|---|
| github.com | `gh pr create`, then `gh pr merge --squash` | `gh pr create` |
| any other https or ssh host | `glab mr create`, then `glab mr merge --squash` | `glab mr create` |
| a local path or `file://` | pushes straight to the team branch | pushes a `mirror/<date-time>-<commit>` branch |

The push signs in through git's credential manager and `gh` through its own sign-in; `glab` gets the [GitLab sign-in](gitlab.md#sign-in). `glab` names the project by its full URL and runs outside any checkout. Lite stores no password or token. When the host refuses the merge (a protected branch, a required review), the result is "PR opened" with its link, and nothing is recorded as published until a later publish merges.

On GitLab, `glab mr merge` sets auto-merge by default, so while a pipeline runs it exits 0 and leaves the request open. Lite therefore reads the request back (`glab mr view <number> --output json`) and takes GitLab's state as the verdict:

| Request after the merge command | The result says | Recorded as published |
|---|---|---|
| `merged` | published and merged | yes |
| `opened`, command exited 0 | MR opened, set to merge when its pipeline passes | no |
| not merged, command failed | PR opened, with the refusal | no |
| unreadable, or `locked` mid-merge | merge not confirmed, with the reason | no |

A request GitLab merges later, or one merged by hand, is recorded by the next check that sees it on the team main, so it is never listed among the team-side commits. **Publish all** counts only a merge as published and names the apps whose request is still open.

## Live check

`scripts/team_mirror_live_check.py` drives the GitLab route end to end against one private test project on a real GitLab host, through Lite's own publish and forge code. It is not part of the gate: it needs the network and a sign-in, and it takes a few minutes.

It needs two settings in `config/webapp_config.json`:

- `team_mirror_test_project`: the project's full https URL, on the host Settings > GitLab names (gitlab.com when empty).
- The GitLab sign-in: the [token location](gitlab.md#sign-in) in Settings > GitLab, or with none set glab's own sign-in. The token is read only by `glab`; the check never logs, prints or stores it.

Run it from the repo root:

```powershell
.\.venv\Scripts\python.exe -m scripts.team_mirror_live_check            # every case
.\.venv\Scripts\python.exe -m scripts.team_mirror_live_check --create   # first run: creates the project
```

`--create` makes the project once, private, directly under the signed-in account, with a marker in its description. Every other run reuses it, and the check refuses to run when the configured URL is empty, names another host, or the project's path, marker or private visibility does not match, so it can never write to a real team repo. Its output names the project only as `<test project>`.

Each case publishes a scratch personal repo from a temp folder, so no live link or mirror state is touched. The cases and what each one checks:

| Case | Project setting | Expected card |
|---|---|---|
| Merge on, twice | defaults | Published and merged; the team main then matches, and the second description lists only the new commit |
| Merge off | defaults | PR opened, not merged; the request stays open and lists only its commit |
| Pipeline required | Pipelines must succeed, with a CI file that sleeps and passes | MR opened, set to merge when its pipeline passes, then merged once it passes |
| Squash 'Require' | Squash commits: Require | Published and merged |
| Squash 'Do not allow' | Squash commits: Do not allow | Published and merged (GitLab ignores Lite's `--squash`) |
| Fast-forward, diverged | Merge method: fast-forward, team main moved after the push | PR opened, naming the fast-forward setting and the rebase |

Each step prints `PASS`, `FAIL` or `UNKNOWN` with the result and card text, and the exit code is 0 only when every step passed. A step whose outcome GitLab did not establish is `UNKNOWN`, never a pass: on gitlab.com a pipeline started by an account that has not completed identity verification fails before any job runs, so the pipeline case stays `UNKNOWN` until the account is verified. The check cleans up inside the test project only: before and after, it closes open requests, deletes `mirror/` branches and resets the three merge settings.

## The privacy scan

The rules are the personal-data ratchet's, from the copy Lite carries in `src/team_mirror/_vendored/` (declared in `.fleet.toml` `[vendored]`): absolute user paths, personal email addresses, the owner's handle used as a value, and every word in the ratchet's machine-local term list. The webapp config's `mirror_scan_terms` adds words on top. The handle comes from the personal repo's GitHub `origin` or the term list's `handles`. A rule with nothing to read makes the scan `unknown`, and `unknown` blocks a publish just as a match does. A term list that is missing or unusable shows as one line naming where it was looked for and what to do. A submodule has no file content to read, so it is `unknown` too. The scanner is part of the app, not an installed package, so it arrives with every update, including the page's Pull, which does not install the gate's packages; if it still cannot load, the block line names the error and the missing module. A line can keep an exception with the ratchet's own `<rule>-exempt: <reason>` marker.

## Findings in the sheet

The Publish sheet groups the findings by file, with a count per file, and shows each one as its line number, rule and the line itself (about 120 characters) with the match marked. That text goes only to the owner's sheet, over the passkey-gated preview and publish routes: it is never logged, saved, put in the PR or commit, or sent to the hub (which drafts from commit subjects alone).

## Publish anyway

A reviewed, harmless hit (a test constant that happens to hold a listed word) can be published over, unless the app's copy is [behind its origin](#a-copy-behind-its-origin). The sheet states how many findings in how many files will go to the team repo, and Publish stays off until the **Publish anyway** switch is on. The server scans again and holds the override to the findings that were reviewed: a request without the switch is refused, and so is one whose findings have changed since the preview, which the sheet then shows afresh with the switch off.

- An `unknown` scan has no override, even beside findings: the fix is the term list.
- A match in the PR title or text has no override either: edit it out of the PR text, and Publish can be pressed.
- **Publish all** never overrides: an app with a match, or whose scan could not run, is skipped with "open it to review" and the run carries on.

Each override is kept in this computer's mirror state as a time, a finding count and the pushed commit, recorded at the push, so an unmerged PR has its record too. Neither the PR text nor the commit mentions it.

## The term list

The term list is a private TOML file on each computer that publishes. It is never committed, copied or sent anywhere, and Lite ships no default one. Lite looks for it at:

1. the path in **Settings > Folders > Privacy term list**, when one is set;
2. else the file the `PERSONAL_DATA_TERMS` environment variable names;
3. else `~/.config/personal-data/terms.toml` (`~` is your user folder, on Windows too).

It holds five lists of strings. Write every key, empty where there is nothing to block, because a missing key leaves its rule `unknown` and publishing stays off. Each term is at least 3 characters, and matches whole words in any letter case.

```toml
names = []    # people's names
handles = []  # account names
emails = []   # email addresses
domains = []  # private domains
apps = []     # private app or project names
```

No other key is allowed. Saving a path in Settings stores only the path, in `config/webapp_config.json`.

## Speed and logs

Each preview and publish logs every phase with its duration at info level: fetching the app's origin, fetching the app's main, fetching the team main, building the tree, drafting the PR text, the privacy scan with its file count, and listing the changes. The hub drafts the PR text while the files are scanned, so a slow hub costs only the time it takes beyond the scan.

## Status

Each app under the projects folder is Not linked, Up to date, Team changed, N to publish, Never published, or not yet checked; a check that fails says Could not check. A row check fetches both mains and compares the two commits: it builds no tree and runs no privacy scan, so it never says whether a publish would be blocked. Preview and publish do, and they stay the only things that decide. Every linked row carries exactly one state chip, the first that holds of: blue Up to date, yellow Team changed (a team-side commit, which needs a look before publishing), yellow N to publish, yellow Never published. Only a state just read gets those two colours; a saved one past its time reads stale and one never read or not readable reads unknown, both neutral, and a check that got no answer says check failed. Up to date means the snapshot tree would equal the team main's tree (no difference outside the leave-out paths and no team file under them), worked out from the commits, so neither repo carries any bookkeeping. N counts personal commits since the last recorded publish; before the first publish the count is not known and the row says Never published (To publish when a publish was recorded but its commit is gone from the app's history).

The list is two foldable sections, Linked (open) and Not linked (folded), so the apps that publish are found without scrolling past the others. Inside each, the rows go by the forge of the app's own origin, then A to Z.

The list itself never fetches: it shows each row's last saved answer, which survives a restart. A row is checked again once that answer is 30 minutes old, when its link changes, after a publish, or when the owner refreshes the row or the card. At most three rows are checked at once, so one slow team repo does not hold up the others. Each check logs its result and duration at info level (`team mirror: check <app>: <state> after N s`), so a slow repo shows in the log.

## Where state lives

- Links (`team_mirrors`: team URL, branch, leave-out paths), `mirror_scan_terms` and `mirror_term_list_path`: the machine-local `config/webapp_config.json`, never committed.
- The last publish per app, and each [override](#publish-anyway) (time, finding count, commit): `team-mirror-state.json` in the runtime data root.
- The last status row per app: `team-mirror-status.json` in the runtime data root, safe to delete. It holds a hash of the link, the state, the counts and the check time: no file content, no term and no git message.
- The scratch repos: `team-mirror/<app>` in the runtime data root, safe to delete; the next check rebuilds them.

## API

| Route | Gate | What it does |
|---|---|---|
| `GET /api/team-mirror` | token | every app's row from its saved status, with no fetch, the work identity (`identity_error` says why when it could not be read) and the default leave-out paths |
| `GET /api/team-mirror-status/{app}` | token | one linked app's row, checked now when the saved one is due; `?refresh=1` checks regardless |
| `PUT /api/team-mirror/links/{app}` | passkey | saves `team_url`, `branch`, `leave_out` |
| `DELETE /api/team-mirror/links/{app}` | passkey | removes the link |
| `POST /api/team-mirror/test-access` | passkey | a read-only `ls-remote`, with a distinct message for a wrong URL, a refused sign-in, an unreachable host or a missing branch |
| `POST /api/team-mirror/{app}/preview` | passkey | the changed files, scan result, team-side commits and drafted PR text, writing nothing |
| `GET /api/team-mirror/{app}/preview-step` | passkey | `{step}`: what the running preview is doing, empty when none is |
| `POST /api/team-mirror/{app}/pull` | passkey | fast-forwards the app folder to its origin, or answers `skipped` / `failed` with the reason |
| `POST /api/team-mirror/{app}/publish` | passkey | `mode` (`merge` or `pr_only`), `confirm_team_changes`, an optional edited `pr_body`, `publish_anyway` (the preview's `scan.review`, sent only with the switch on); every check runs again here |

## PR text

The PR text is drafted by the local LLM hub from the commit subjects when one is [known](config.md#hub-address), and falls back to the plain list of subjects when there is none or it does not answer. The subjects are those of the commits since the last publish that was sent (at most 50), whoever merged it and whenever: a request Lite did not see merge still moves the point, so one that is closed unmerged leaves its commits out of the next text even though the next request carries their changes. A publish whose request could not be opened moves nothing. With no point to count from, the text is one line saying so (no earlier publish recorded on this computer, or the recorded commit not found in the app's main history) and never the whole history. The Publish sheet's commit count starts at the same point, so it reads **first publish** or **previous publish point unknown** in those two cases. It can differ from the row's N, which counts from the last publish Lite saw merge ([Status](#status)).
