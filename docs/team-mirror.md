# Team Mirror

Team Mirror publishes an app from its personal repo to a team repo as one clean snapshot commit, whenever the owner presses Publish. Ten personal commits in a day become one team commit. The team repo never sees a personal commit, name or address, and nothing flows back from the team repo.

## The card

The **Team mirrors** card on the Code tab, after Projects and closed by default, lists every git project under the projects folder with its state and reads only while it is open. A row with no link opens **Link team repo**: the team URL, the branch, leave-out paths one per line, the commit author read from this computer's git config, and **Test access**. A linked row opens **Publish**: the files that change, the scan result, any team-side commits with a switch to replace them, the editable PR text and a **Merge after opening the PR** switch that turns the button into **Open PR only**. While the preview runs, the sheet names the step it is in. A line under a disabled button says every reason it is off, which holds for both of its labels. A linked row's kebab reopens the link to edit or remove it. **Publish all** publishes and merges, one at a time, every app that is behind with nothing to confirm.

## What a publish does

1. Lite fetches the personal main and the team main into a scratch repo it owns under the runtime data root; nothing is checked out there. The live app folder is only read: a fetch from it writes nothing there. The personal main is the remote-tracking `origin/main` when there is one, so an unpushed local commit is never published.
2. It lays out the personal main's tree in the scratch index, removes the link's leave-out paths, and writes that tree. Files git ignores (`.env`, local config, the venv) are never in a commit tree, so they cannot be published.
3. The privacy scan reads every file of that tree, from the same git blobs a push sends, plus the PR title and text. A match stops the publish and names the file, line and rule, never the matched text.
4. If the team main has commits this computer did not publish, the publish stops and lists them until the owner confirms a second time, because publishing makes the team copy identical to the personal main again. A first publish onto a seeded team repo asks the same way.
5. Lite commits the tree with the team main as its only parent, author and committer both this computer's global git identity, and pushes it. A push is never forced, so a team main that moved in between refuses the push.
6. It records the published personal commit and the resulting team commit in `team-mirror-state.json` in the runtime data root, so the next PR text covers only what changed since and the next team-side check knows where the mirror left off.

## Where it publishes

The team URL's host picks the route:

| Team URL | Publish and merge | Open PR only |
|---|---|---|
| github.com | `gh pr create`, then `gh pr merge --squash` | `gh pr create` |
| any other https or ssh host | `glab mr create`, then `glab mr merge --squash` | `glab mr create` |
| a local path or `file://` | pushes straight to the team branch | pushes a `mirror/<date-time>` branch |

Sign-in is git's credential manager and the forge CLI's own; Lite stores no password or token. When the host refuses the merge (a protected branch, a required review), the result is "PR opened" with its link, and nothing is recorded until a later publish merges.

## The privacy scan

The rules are the personal-data ratchet's, from the vendored `scripts/personal_data_ratchet.py`: absolute user paths, personal email addresses, the owner's handle used as a value, and every word in the ratchet's machine-local term list. The webapp config's `mirror_scan_terms` adds words on top. The handle comes from the personal repo's GitHub `origin` or the term list's `handles`. A rule with nothing to read makes the scan `unknown`, and `unknown` blocks a publish just as a match does. A term list that is missing or unusable shows as one line naming where it was looked for and what to do. A submodule has no file content to read, so it is `unknown` too. A line can keep an exception with the ratchet's own `<rule>-exempt: <reason>` marker.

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

Each app under the projects folder is Not linked, Up to date, N commits behind, or Blocked. Up to date means the snapshot tree equals the team main's tree, worked out fresh, so neither repo carries any bookkeeping. N counts personal commits since the last recorded publish; before the first publish the count is not known and the page says so. Blocked means the scan matched or could not run. A row is reused for 30 minutes unless the page asks for a refresh.

## Where state lives

- Links (`team_mirrors`: team URL, branch, leave-out paths), `mirror_scan_terms` and `mirror_term_list_path`: the machine-local `config/webapp_config.json`, never committed.
- The last publish per app: `team-mirror-state.json` in the runtime data root.
- The scratch repos: `team-mirror/<app>` in the runtime data root, safe to delete; the next check rebuilds them.

## API

| Route | Gate | What it does |
|---|---|---|
| `GET /api/team-mirror` | token | every app's row and the work identity; `?refresh=1` skips the cache |
| `PUT /api/team-mirror/links/{app}` | passkey | saves `team_url`, `branch`, `leave_out` |
| `DELETE /api/team-mirror/links/{app}` | passkey | removes the link |
| `POST /api/team-mirror/test-access` | passkey | a read-only `ls-remote`, with a distinct message for a wrong URL, a refused sign-in, an unreachable host or a missing branch |
| `POST /api/team-mirror/{app}/preview` | passkey | the changed files, scan result, team-side commits and drafted PR text, writing nothing |
| `GET /api/team-mirror/{app}/preview-step` | passkey | `{step}`: what the running preview is doing, empty when none is |
| `POST /api/team-mirror/{app}/publish` | passkey | `mode` (`merge` or `pr_only`), `confirm_team_changes`, an optional edited `pr_body`; every check runs again here |

The PR text is drafted by the local LLM hub from the commit subjects when `llm_hub_url` is set, and falls back to the plain list of subjects when it is not set or does not answer.
