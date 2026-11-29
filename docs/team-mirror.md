# Team Mirror

Team Mirror publishes an app from its personal repo to a team repo as one clean snapshot commit, whenever the owner presses Publish. Ten personal commits in a day become one team commit. The team repo never sees a personal commit, name or address, and nothing flows back from the team repo.

## The card

The **Team mirrors** card on the Code tab, after Projects and closed by default, lists every git project under the projects folder with its state and reads only while it is open. It opens at once: every row shows its last saved state and how long ago that was checked, then the rows that are due are checked one by one. Each linked row has its own refresh, and **Refresh** on the card checks them all. A row with no link opens **Link team repo**: the team URL, the branch, leave-out paths one per line, the commit author read from this computer's git config, and **Test access**. A linked row opens **Publish**: the files that change, the scan result (with **Publish anyway** when it found something), any team-side commits with a switch to replace them, the editable PR text and a **Merge after opening the PR** switch that turns the button into **Open PR only**. While the preview runs, the sheet names the step it is in. A line under a disabled button says every reason it is off, which holds for both of its labels. A linked row's kebab reopens the link to edit or remove it. **Publish all** publishes and merges, one at a time, every app that a current check found behind with nothing to confirm; a row still being checked waits.

## What a publish does

1. Lite fetches the personal main and the team main into a scratch repo it owns under the runtime data root; nothing is checked out there. The live app folder is only read: a fetch from it writes nothing there. The personal main is the remote-tracking `origin/main` when there is one, so an unpushed local commit is never published.
2. It lays out the personal main's tree in the scratch index, removes the link's leave-out paths, and writes that tree. Files git ignores (`.env`, local config, the venv) are never in a commit tree, so they cannot be published.
3. The privacy scan reads every file of that tree, from the same git blobs a push sends, plus the PR title and text. A match stops the publish and names the file, line and rule, unless the owner chose [Publish anyway](#publish-anyway).
4. If the team main has commits this computer did not publish, the publish stops and lists them until the owner confirms a second time, because publishing makes the team copy identical to the personal main again. A first publish onto a seeded team repo asks the same way.
5. Lite commits the tree with the team main as its only parent, author and committer both this computer's global git identity, and pushes it. A push is never forced, so a team main that moved in between refuses the push.
6. It records two things in `team-mirror-state.json` in the runtime data root. The personal commit it sent is recorded once the push and any request are made, merged or not, so the next [PR text](#pr-text) covers only what changed since. The published personal commit and the resulting team commit are recorded when Lite sees the merge, so the next team-side check knows where the mirror left off.

## Where it publishes

The team URL's host picks the route:

| Team URL | Publish and merge | Open PR only |
|---|---|---|
| github.com | `gh pr create`, then `gh pr merge --squash` | `gh pr create` |
| any other https or ssh host | `glab mr create`, then `glab mr merge --squash` | `glab mr create` |
| a local path or `file://` | pushes straight to the team branch | pushes a `mirror/<date-time>` branch |

The push signs in through git's credential manager and `gh` through its own sign-in; `glab` gets the [GitLab sign-in](gitlab.md#sign-in). `glab` names the project by its full URL and runs outside any checkout. Lite stores no password or token. When the host refuses the merge (a protected branch, a required review), the result is "PR opened" with its link, and nothing is recorded as published until a later publish merges.

On GitLab, `glab mr merge` sets auto-merge by default, so while a pipeline runs it exits 0 and leaves the request open. Lite therefore reads the request back (`glab mr view <number> --output json`) and takes GitLab's state as the verdict:

| Request after the merge command | The result says | Recorded as published |
|---|---|---|
| `merged` | published and merged | yes |
| `opened`, command exited 0 | MR opened, set to merge when its pipeline passes | no |
| not merged, command failed | PR opened, with the refusal | no |
| unreadable, or `locked` mid-merge | merge not confirmed, with the reason | no |

A request GitLab merges later is not recorded either, so the next publish of newer changes lists that mirror commit among the team-side commits and asks to confirm. **Publish all** counts only a merge as published and names the apps whose request is still open.

## The privacy scan

The rules are the personal-data ratchet's, from the vendored `scripts/personal_data_ratchet.py`: absolute user paths, personal email addresses, the owner's handle used as a value, and every word in the ratchet's machine-local term list. The webapp config's `mirror_scan_terms` adds words on top. The handle comes from the personal repo's GitHub `origin` or the term list's `handles`. A rule with nothing to read makes the scan `unknown`, and `unknown` blocks a publish just as a match does. A term list that is missing or unusable shows as one line naming where it was looked for and what to do. A submodule has no file content to read, so it is `unknown` too. A line can keep an exception with the ratchet's own `<rule>-exempt: <reason>` marker.

## Findings in the sheet

The Publish sheet groups the findings by file, with a count per file, and shows each one as its line number, rule and the line itself (about 120 characters) with the match marked. That text goes only to the owner's sheet, over the passkey-gated preview and publish routes: it is never logged, saved, put in the PR or commit, or sent to the hub (which drafts from commit subjects alone).

## Publish anyway

A reviewed, harmless hit (a test constant that happens to hold a listed word) can be published over. The sheet states how many findings in how many files will go to the team repo, and Publish stays off until the **Publish anyway** switch is on. The server scans again and holds the override to the findings that were reviewed: a request without the switch is refused, and so is one whose findings have changed since the preview, which the sheet then shows afresh with the switch off.

- An `unknown` scan has no override, even beside findings: the fix is the term list.
- A match in the PR title or text has no override either: edit it out of the PR text, and Publish can be pressed.
- **Publish all** never overrides.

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

Each preview and publish logs every phase with its duration at info level: fetching the app's main, fetching the team main, building the tree, drafting the PR text, the privacy scan with its file count, and listing the changes. The hub drafts the PR text while the files are scanned, so a slow hub costs only the time it takes beyond the scan.

## Status

Each app under the projects folder is Not linked, Up to date, N behind, Not published, or not yet checked; a check that fails says Could not check. A row check fetches both mains and compares the two commits: it builds no tree and runs no privacy scan, so it never says whether a publish would be blocked. Preview and publish do, and they stay the only things that decide. Every linked row carries its state as a chip: blue Up to date, yellow N behind or Not published. Only a state just read gets those two colours; a saved one past its time reads stale and one never read or not readable reads unknown, both neutral, and a check that got no answer says check failed. Up to date means the snapshot tree would equal the team main's tree (no difference outside the leave-out paths and no team file under them), worked out from the commits, so neither repo carries any bookkeeping. N counts personal commits since the last recorded publish; before the first publish the count is not known and the row says Not published.

The list puts the linked apps first, then the rest, each A to Z, under a Linked and a Not linked heading, so the apps that publish are found without scrolling past the others.

The list itself never fetches: it shows each row's last saved answer, which survives a restart. A row is checked again once that answer is 30 minutes old, when its link changes, after a publish, or when the owner refreshes the row or the card. At most three rows are checked at once, so one slow team repo does not hold up the others. Each check logs its result and duration at info level (`team mirror: check <app>: <state> after N s`), so a slow repo shows in the log.

## Where state lives

- Links (`team_mirrors`: team URL, branch, leave-out paths), `mirror_scan_terms` and `mirror_term_list_path`: the machine-local `config/webapp_config.json`, never committed.
- The last publish per app, and each [override](#publish-anyway) (time, finding count, commit): `team-mirror-state.json` in the runtime data root.
- The last status row per app: `team-mirror-status.json` in the runtime data root, safe to delete. It holds a hash of the link, the state, the counts and the check time: no file content, no term and no git message.
- The scratch repos: `team-mirror/<app>` in the runtime data root, safe to delete; the next check rebuilds them.

## API

| Route | Gate | What it does |
|---|---|---|
| `GET /api/team-mirror` | token | every app's row from its saved status, with no fetch, and the work identity |
| `GET /api/team-mirror-status/{app}` | token | one linked app's row, checked now when the saved one is due; `?refresh=1` checks regardless |
| `PUT /api/team-mirror/links/{app}` | passkey | saves `team_url`, `branch`, `leave_out` |
| `DELETE /api/team-mirror/links/{app}` | passkey | removes the link |
| `POST /api/team-mirror/test-access` | passkey | a read-only `ls-remote`, with a distinct message for a wrong URL, a refused sign-in, an unreachable host or a missing branch |
| `POST /api/team-mirror/{app}/preview` | passkey | the changed files, scan result, team-side commits and drafted PR text, writing nothing |
| `GET /api/team-mirror/{app}/preview-step` | passkey | `{step}`: what the running preview is doing, empty when none is |
| `POST /api/team-mirror/{app}/publish` | passkey | `mode` (`merge` or `pr_only`), `confirm_team_changes`, an optional edited `pr_body`, `publish_anyway` (the preview's `scan.review`, sent only with the switch on); every check runs again here |

## PR text

The PR text is drafted by the local LLM hub from the commit subjects when `llm_hub_url` is set, and falls back to the plain list of subjects when it is not set or does not answer. The subjects are those of the commits since the last publish that was sent (at most 50), whoever merged it and whenever: a request Lite did not see merge still moves the point, so one that is closed unmerged leaves its commits out of the next text even though the next request carries their changes. A publish whose request could not be opened moves nothing. With no point to count from, the text is one line saying so (no earlier publish recorded on this computer, or the recorded commit not found in the app's main history) and never the whole history.
