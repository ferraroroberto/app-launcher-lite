<!-- Generated from docs/ux-surfaces.yaml by scripts/ux_surface_map.py. Do not edit: change the map and re-run. -->

# UX surface map: App Launcher Lite

Every surface a person can reach in this app, each under a stable id that its root element carries as `data-surface`. Each area has a diagram of how its surfaces connect; a rounded node is a surface in another area.

One single-page app: five tabs (Board, Code, Team, Apps, Jobs) in the vendored nav, Settings behind the gear in every tab's header. Phone first; at 1100px and wider with a fine pointer the nav is a left rail and the Code tab is a list beside the session view. Every sheet is a native dialog with a header close and one full-width primary action. The coding agent is GitHub Copilot CLI and the forge is GitLab, so the Board lists GitLab issues and merge requests and the Code tab launches Copilot. Features that need a folder or a registry (Team OS skills, mini apps, the chief) show their empty state until Settings points at one. Ids are `<area>.<surface>`; the e2e capture hook takes the same ids.

Walked 2026-11-18 against build `52a7d40`, at widths 390, 1280, themes light, dark.

## Areas

| Area | Surfaces |
|---|---|
| [Chrome](#chrome) | 12 |
| [Code](#code) | 20 |
| [Terminal](#terminal) | 9 |
| [Chat](#chat) | 8 |
| [Screen](#screen) | 4 |
| [Apps](#apps) | 12 |
| [Jobs](#jobs) | 10 |
| [Team OS](#team-os) | 10 |
| [Board](#board) | 23 |
| [Settings](#settings) | 25 |
| [Keys and gestures](#keys-and-gestures) | 4 |

## Chrome

What every tab shares - the nav, each tab's header, the toast and the dialogs any tab can raise.

```mermaid
flowchart LR
  s0["Primary navigation"]
  s1["Tab header"]
  s2["PC load sheet"]
  s3["Toast"]
  s4["Settings file banner"]
  s5["New version banner"]
  s6["Sign-in sheet"]
  s9["Confirm dialog"]
  s10["No session open"]
  s11["Build readout"]
  s12["Update available toast"]
  s13["Restart sheet"]
  s87(["Board tab · Board"])
  s14(["Code tab · Code"])
  s77(["Team OS tab · Team OS"])
  s55(["Apps tab · Apps"])
  s67(["Jobs tab · Jobs"])
  s110(["Settings page · Settings"])
  s51(["Screen view · Screen"])
  s19(["Session menu · Code"])
  s32(["Project changed file menu · Code"])
  s33(["Changed files bar menu · Code"])
  s36(["Overlay session menu · Terminal"])
  s57(["Running app menu · Apps"])
  s60(["Listener menu · Apps"])
  s73(["Job menu · Jobs"])
  s81(["Skill menu · Team OS"])
  s84(["Conversation menu · Team OS"])
  s85(["Skill file · Team OS"])
  s99(["Playbook row menu · Board"])
  s101(["Leftover worktrees card · Board"])
  s104(["Drawer steer row · Board"])
  s105(["Drawer menu · Board"])
  s0 -->|"Board"| s87
  s0 -->|"Code"| s14
  s0 -->|"Team"| s77
  s0 -->|"Apps"| s55
  s0 -->|"Jobs"| s67
  s1 -->|"CPU reading"| s2
  s1 -->|"gear"| s110
  s2 -->|"Screen View live"| s51
  s14 -->|"header"| s1
  s19 -->|"Stop and Restart"| s9
  s32 -->|"Discard changes or Delete file"| s9
  s33 -->|"a Discard all choice"| s9
  s36 -->|"Download snapshot (Save file)"| s9
  s36 -->|"Stop and kill"| s9
  s57 -->|"Stop"| s9
  s60 -->|"Stop process"| s9
  s73 -->|"Remove"| s9
  s81 -->|"Start with arguments, a one-line field sent after the skill's command and refused when it holds a line break, more than 300 characters or a shell symbol"| s9
  s84 -->|"Rename, a name field that keeps the date"| s9
  s85 -->|"Delete log"| s9
  s99 -->|"Delete"| s9
  s101 -->|"Remove"| s9
  s104 -->|"Restart"| s9
  s105 -->|"Stop"| s9
```

### `chrome.nav` Primary navigation

- **Root:** `data-surface`
- **Reach:** always on screen
- **Holds:**
  - five tabs in order Board, Code, Team, Apps, Jobs, each an icon and a label
  - a count badge on the Board tab while something waits on the owner
- **Does:**
  - switches the pane and keeps the choice in the page state
  - a tab switch leaves Settings and, in the wide layout, closes the docked session view when Code is left
- **Phone:** a floating pill at the bottom edge
- **Desktop:** a left rail 80px wide
- **Why:** the fleet navigation contract; Settings is no tab, the header gear opens it
- **Leads to:**
  - [Board tab](#boardtab-board-tab) (Board)
  - [Code tab](#codetab-code-tab) (Code)
  - [Team OS tab](#teamtab-team-os-tab) (Team)
  - [Apps tab](#appstab-apps-tab) (Apps)
  - [Jobs tab](#jobstab-jobs-tab) (Jobs)

### `chrome.home-head` Tab header

- **Root:** none — the same vendored home-head markup sits at the top of all six panes, so no single id can name it.
- **Reach:** the top of every tab and of Settings
- **Holds:**
  - the tab's icon and title
  - one status line that names only exceptions, worst first, and falls back to a plain count
  - the CPU reading button, a muted percentage that takes a tone at 70 and 90 percent and shows a dash when the server could not read it
  - a small dot on the CPU reading's corner while the hub reports the machine as watch or needing action
  - the theme toggle
  - the Settings gear
- **Does:**
  - the CPU reading opens the PC load sheet
  - the theme toggle flips light and dark and keeps the choice
  - the gear opens Settings
- **States:** the gear is the only way into Settings; Settings itself shows no gear
- **Leads to:**
  - [PC load sheet](#chromecpu-sheet-pc-load-sheet) (CPU reading)
  - [Settings page](#settingspane-settings-page) (gear)

### `chrome.cpu-sheet` PC load sheet

- **Root:** `data-surface`
- **Reach:** the CPU reading in any tab header
- **Holds:**
  - the PC's private IP address
  - a Health row with the hub's verdict (OK, Watch, Needs action or Not confirmed) and the hub's reason and suggested fix under it
  - rows for ports in use, memory commit, the load on each disk, the top port holders and the last port exhaustion, when the hub measured them
  - with those rows, the top five memory users under Commit, each with its name, process id, size and app label when the hub gives one, or Not available when the hub sends no readable list
  - the load reading and what is using it
  - a Screen row with a View live action
  - a toast area for the result of a copy
  - Done
- **Does:**
  - Copy on the IP row puts the address on the clipboard
  - View live opens the Screen view
- **States:**
  - Unknown instead of an address, with Copy disabled, when the PC's address could not be read
  - Not confirmed instead of OK, with the reason in words, when no hub is set, the hub does not answer in time, its answer is not a verdict or the last reading is too old; the machine rows are then absent
- **Leads to:** [Screen view](#screenview-screen-view) (Screen View live)

### `chrome.toast` Toast

- **Root:** `data-surface`
- **Reach:** shown by an action's result, a copy, a long-press hint or a context ring tap
- **Holds:** one status line that dismisses itself
- **States:** lives on the body, outside the app wrapper, so the nav cannot clip it

### `chrome.config-error` Settings file banner

- **Root:** `data-surface`
- **Reach:** appears by itself above every tab while the settings file cannot be read, or its session retention value is unusable
- **Holds:**
  - for an unreadable file, the file, the parse error, and that remote access is off until the file is fixed and the app restarted
  - for an unusable retention value, the file, the key, the value, and that no session files are deleted until it is fixed and the app restarted
- **States:**
  - hidden whenever the settings file reads with a usable retention value, or is not there yet
  - for an unreadable file only the PC itself sees it, since every other caller is refused outright

### `app.update-banner` New version banner

- **Root:** `data-surface`
- **Reach:** appears by itself when the server reports a build other than the one the page booted on
- **Holds:**
  - the text New version available
  - Reload
  - a dismiss button
- **Does:**
  - Reload reloads the page; it is only ever the user's tap
  - dismiss keeps it down until the server moves to yet another build
- **States:** a server back on the boot build hides it
- **Why:** the vendored build-watch component stamps this id itself, and every fleet app lists it

### `shared.login` Sign-in sheet

- **Root:** none — the vendored sign-in component builds the sheet itself and this copy does not stamp an id.
- **Reach:** raised by any request the server answers with 401
- **Holds:** a password field and the sign-in action
- **Does:** a successful sign-in stores the token and boots the page again
- **States:** only one sheet is open however many requests fail at once

### `chrome.confirm-dialog` Confirm dialog

- **Root:** `data-surface`
- **Reach:**
  - stopping a session or a running app, removing a job, running a job that asks for confirmation, and other destructive or costly actions
  - discarding a project's changes in Show changes (the sheet names the files and any live session in that folder)
  - removing a leftover worktree on the Board (the sheet names what is lost)
  - saving a session snapshot once it is built (Save file downloads it to this device)
- **Holds:**
  - a title and a message
  - an optional typed-confirmation field
  - the Confirm action
- **Does:** Confirm resolves the action; the header close or Escape cancels it
- **Why:** one themed dialog stands in for the browser's confirm so a phone shows the same sheet everywhere

### `chrome.detail-empty` No session open

- **Root:** `data-surface`
- **Reach:** the Code tab in the wide layout while no session is open
- **Holds:** No session open and the line A session opens here, beside the list
- **States:** hidden below 1100px and on a coarse pointer
- **Desktop:** the detail pane's resting state

### `chrome.build-readout` Build readout

- **Root:** `data-surface`
- **Reach:** the foot of every pane
- **Holds:** the build identity of the running server
- **Does:** a tap or Enter opens the restart sheet
- **Why:** the vendored page-foot, so a phone shows which build it is looking at

### `app.startup-update` Update available toast

- **Root:** `data-surface`
- **Reach:** appears at page load when the once-per-start update check found the checkout behind, or the Update automatically setting already pulled it
- **Holds:**
  - Update available with Pull and restart, or Update downloaded with Restart
  - a dismiss button
- **Does:**
  - Pull and restart pulls the checkout, then restarts the webapp and reloads once the new build is confirmed; Restart skips the pull
  - it restarts only the app, never the session-host
  - nothing restarts without that tap
  - a dismissed toast stays down until the app starts again
- **States:**
  - nothing when the checkout is up to date or the check has not finished
  - with Update automatically on, a checkout that is ahead, diverged, dirty, on another branch or unreadable says why it was not updated
  - a refused or failed pull says so and restarts nothing
  - refused without the passkey (or the PC itself), a restart already running, failed, not confirmed, timed out
- **Why:** the fleet's vendored page-foot startup-update toast; the server half is src/self_restart.py, started by the app's lifespan on the primary checkout only

### `app.restart-sheet` Restart sheet

- **Root:** `data-surface`
- **Reach:** a tap on the build readout
- **Holds:**
  - a picker, Restart app or Restart session-host
  - a status line and, after a failure, the recipe's last log lines
  - one primary action named after the picked target
- **Does:**
  - Restart app runs the repo's own tray restart, waits for the new build and reloads
  - Restart session-host first shows how many live terminal sessions it will end, and runs only on a second tap, Restart anyway
  - a failed, timed-out or unconfirmed restart says so and does not reload
- **States:** refused without the passkey (or the PC itself), a restart already running, restarted, restarted on a build that is not the checkout's, restarted with the build not confirmed, failed, not confirmed, timed out
- **Why:** the fleet's vendored page-foot restart sheet; the app declares its two targets in app/webapp/restart_targets.py

## Code

The default tab. The session list and the project list; a session opens in the terminal overlay.

```mermaid
flowchart LR
  s14["Code tab"]
  s15["Usage"]
  s16["Usage menu"]
  s17["Usage details sheet"]
  s18["Sessions"]
  s19["Session menu"]
  s20["Stopped chief menu"]
  s21["Projects"]
  s22["Launch preset menu"]
  s23["Project menu"]
  s24["Sync all sheet"]
  s25["Team mirrors"]
  s26["Publish all sheet"]
  s27["Link team repo sheet"]
  s28["Publish sheet"]
  s29["History sheet"]
  s30["Changes overlay"]
  s31["Changed file menu"]
  s32["Project changed file menu"]
  s33["Changed files bar menu"]
  s0(["Primary navigation · Chrome"])
  s1(["Tab header · Chrome"])
  s34(["Session overlay · Terminal"])
  s40(["Links sheet · Terminal"])
  s39(["Rename session · Terminal"])
  s9(["Confirm dialog · Chrome"])
  s116(["Chief sheet · Settings"])
  s124(["Folders sheet · Settings"])
  s36(["Overlay session menu · Terminal"])
  s45(["Turn cards and step lines · Chat"])
  s46(["File chip menu · Chat"])
  s101(["Leftover worktrees card · Board"])
  s0 -->|"Code"| s14
  s14 -->|"Usage"| s15
  s14 -->|"Sessions"| s18
  s14 -->|"Projects"| s21
  s14 -->|"header"| s1
  s15 -->|"card tap or kebab"| s16
  s16 -->|"Usage details"| s17
  s16 -->|"History"| s29
  s18 -->|"row tap"| s34
  s18 -->|"row kebab"| s19
  s18 -->|"stopped chief kebab"| s20
  s19 -->|"Links"| s40
  s19 -->|"Rename"| s39
  s19 -->|"Stop and Restart"| s9
  s19 -->|"Chief settings"| s116
  s20 -->|"Chief settings"| s116
  s21 -->|"row kebab"| s23
  s21 -->|"preset dropdown"| s22
  s21 -->|"Sync all"| s24
  s21 -->|"Open Settings"| s124
  s21 -->|"row tap"| s34
  s23 -->|"Show changes"| s30
  s25 -->|"an unlinked row, or a linked row's kebab"| s27
  s25 -->|"a linked row"| s28
  s25 -->|"Publish all"| s26
  s30 -->|"file kebab"| s31
  s30 -->|"project file row kebab"| s32
  s30 -->|"bar kebab"| s33
  s32 -->|"Discard changes or Delete file"| s9
  s33 -->|"a Discard all choice"| s9
  s36 -->|"Changed files"| s30
  s45 -->|"file row"| s30
  s46 -->|"Show changes"| s30
  s101 -->|"See changes"| s30
```

### `code.tab` Code tab

- **Root:** `data-surface`
- **Reach:**
  - the Code tab
  - the page's default tab
- **Holds:**
  - the tab header
  - the Usage card
  - the Sessions card
  - the Projects card
- **Desktop:** the list sits left of the docked session view
- **Leads to:**
  - [Usage](#codeusage-usage) (Usage)
  - [Sessions](#codesessions-sessions) (Sessions)
  - [Projects](#codeprojects-projects) (Projects)
  - [Tab header](#chromehome-head-tab-header) (header)

### `code.usage` Usage

- **Root:** `data-surface`
- **Reach:** the first card on the Code tab
- **Holds:**
  - the pace words beside the title, under pace or ahead of pace in their tone
  - one Copilot · Month row with a bar filled to the share of the Copilot plan's monthly allowance used, as the Copilot CLI's own status line shows it, a tick at the share of the month gone, the percent and the reset date
  - a footnote with today's credits on this machine, after the reason when the plan figure could not be read, and followed by when the plan figure was fetched once this machine has used more than it counts
  - a kebab on the card's head
- **Does:**
  - a tap anywhere on the card, the kebab included, opens the Usage menu
  - the bar is accent on or under pace, attention ahead of it and danger at 90% or more
  - an unreadable plan figure reads unknown with its reason, never 0% and never this machine's share in its place
  - the row's tooltip names the source, the Copilot plan as the CLI last fetched it, its scope, and this machine's credits this month
  - reads every 60 s while the Code tab is on screen, never during page load
- **Why:** one glance says whether the month's Copilot allowance will last
- **Leads to:** [Usage menu](#codeusage-menu-usage-menu) (card tap or kebab)

### `code.usage-menu` Usage menu

- **Root:** `data-surface`
- **Reach:** a tap on the Usage card, or its kebab
- **Holds:** Usage details and History
- **Does:**
  - Usage details opens the Usage details sheet
  - History opens the History sheet
- **Leads to:**
  - [Usage details sheet](#codeusage-sheet-usage-details-sheet) (Usage details)
  - [History sheet](#codehistory-sheet-history-sheet) (History)

### `code.usage-sheet` Usage details sheet

- **Root:** `data-surface`
- **Reach:** Usage details in the Usage menu
- **Holds:** the figures the card's bar and tooltip carry, written out - credits used of the allowance, when the plan figure was fetched, the share of the month gone, the reset date, this machine's credits this month and today, and the source; the source and an unreadable plan's reason are written under their label
- **Does:**
  - an unreadable plan figure reads unknown with its reason and shows no used count
  - a signed-in account's plan figure below this machine's usage by its fetch time stays shown, with a "May lag" note row
  - Done or the header close closes the sheet

### `code.sessions` Sessions

- **Root:** `data-surface`
- **Reach:** the second card on the Code tab, open by default
- **Holds:**
  - the chief's row first, running or stopped
  - one row per session this launcher started, with an avatar, a one-line title and a status line
  - on a Copilot row whose screen shows its AI credits, the figure beside the age
  - a kebab on every row
- **Does:**
  - a row's tap opens the session in the terminal overlay, or in Chat when Open in Chat is on
  - a stopped chief row offers Start; Resume is in its kebab
- **States:** empty - No sessions launched from here yet, with a Show projects action that opens the Projects card
- **Leads to:**
  - [Session overlay](#terminaloverlay-session-overlay) (row tap)
  - [Session menu](#codesession-menu-session-menu) (row kebab)
  - [Stopped chief menu](#codechief-menu-stopped-chief-menu) (stopped chief kebab)

### `code.session-menu` Session menu

- **Root:** `data-surface`
- **Reach:** a session row's kebab
- **Holds:**
  - Terminal and Chat
  - Links
  - Open in new window
  - Copy path
  - Rename
  - Copy link
  - Restart, for a live full-control session of an agent that can resume
  - Stop, in the danger tone
  - for the running chief, Restart and Chief settings
- **Does:**
  - Terminal and Chat open the overlay in that mode
  - Copy link copies the provider's own session URL, else the launcher link, and the toast says which
  - Restart asks for confirmation, then stops the session and starts it again on the same conversation, folder and name; a refusal toasts its reason and leaves the session running
  - Stop asks for confirmation, then kills the session
- **Leads to:**
  - [Links sheet](#terminallinks-sheet-links-sheet) (Links)
  - [Rename session](#terminalrename-dialog-rename-session) (Rename)
  - [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Stop and Restart)
  - [Chief sheet](#settingschief-chief-sheet) (Chief settings)

### `code.chief-menu` Stopped chief menu

- **Root:** `data-surface`
- **Reach:** the kebab on the chief's row while no chief runs
- **Holds:**
  - Resume, which reattaches the most recent chief conversation
  - Chief settings; Restart is hidden while nothing runs
- **Leads to:** [Chief sheet](#settingschief-chief-sheet) (Chief settings)

### `code.projects` Projects

- **Root:** `data-surface`
- **Reach:** the second card on the Code tab, closed by default
- **Holds:**
  - the launch toolbar, with a launch preset dropdown when a preset is saved
  - Sync all and Refresh for the git check
  - a filter box with a favorites toggle
  - three foldable sections by the forge of the project's own origin, each heading with its row count: GitLab (open), GitHub (folded) and Other (folded, for neither or no origin); a section with no rows has no heading
  - in each section one row per project folder, favorites first, with its git flag
  - the time of the last git check
- **Does:**
  - a section heading folds or unfolds it; a fold lasts while the page is open
  - a filter match opens its section, and clearing the filter puts the folds back; the favorites toggle opens nothing
  - a project row launches the coding agent in that folder
  - a preset picked in the toolbar launches it on that preset's model, effort and context
  - Refresh fetches every remote and re-reads branch, changes and ahead or behind
  - Sync all fast-forwards every clean project that is only behind
- **States:**
  - empty - No projects found, with an Open Settings action that opens the Folders sheet
  - filtered to nothing - No projects match the filter, with Clear filter
  - the favorites toggle narrows the list to starred projects
- **Leads to:**
  - [Project menu](#codeproject-menu-project-menu) (row kebab)
  - [Launch preset menu](#codepreset-menu-launch-preset-menu) (preset dropdown)
  - [Sync all sheet](#codegit-sync-sheet-sync-all-sheet) (Sync all)
  - [Folders sheet](#settingsfolders-folders-sheet) (Open Settings)
  - [Session overlay](#terminaloverlay-session-overlay) (row tap)

### `code.preset-menu` Launch preset menu

- **Root:** `data-surface`
- **Reach:** the preset dropdown first on the Projects launch toolbar, drawn only once a preset is saved for a model on the Copilot list
- **Holds:** Default and one row per saved preset, each named with its effort and context tier
- **Does:**
  - picking a row sets the model, effort and context the next launch sends, and is remembered on this device
  - Default sends nothing extra, so the saved Copilot settings apply

### `code.project-menu` Project menu

- **Root:** `data-surface`
- **Reach:** a project row's kebab
- **Holds:** the issues link, Open in VS Code, Show changes, Pull and Open folder
- **Does:**
  - items the project cannot do are greyed with a hint
  - Show changes opens the working-tree overlay
- **Leads to:** [Changes overlay](#codechanges-overlay-changes-overlay) (Show changes)

### `code.git-sync-sheet` Sync all sheet

- **Root:** `data-surface`
- **Reach:** Sync all in the Projects card
- **Holds:**
  - while it runs, "Syncing 3 of 26" with the project being synced
  - the report: how many projects were fast-forwarded, already current, skipped (grouped by reason) and failed
  - the result of the run, project by project
  - Done
- **Does:** Done closes the sheet; closed mid-run, the same count stays in a toast and the totals replace it when the run ends, with Report to reopen the sheet

### `code.team-mirror` Team mirrors

- **Root:** `data-surface`
- **Reach:** the card after Projects on the Code tab, closed by default
- **Holds:**
  - Publish all, counting the linked apps found behind (Publishing N of M while a run is out), and Refresh
  - one row per git project folder, an unlinked one saying Not linked
  - two foldable sections, Linked (open) and Not linked (folded), each heading with its row count; inside, the rows go by the forge of the project's own origin (GitLab, GitHub, Other) and then A to Z, under a heading per forge; a section with no rows has no heading
  - on each linked row, exactly one state chip: blue Up to date, or yellow Team changed, N to publish or Never published, only for a state just read
  - on each linked row, how long ago it was checked and its own refresh button
  - a footer saying a row is checked again after 30 minutes
- **Does:**
  - a section heading folds or unfolds it; a fold lasts while the page is open
  - rows show at once from their last saved state, then the due ones are checked one by one; it reads only while open
  - Refresh checks every linked team repo now, a row's refresh button checks that one
  - a linked row opens the Publish sheet, a row with no link opens the Link sheet
  - a linked row's kebab reopens the Link sheet to edit or remove the link
  - Publish all opens the Publish all sheet on its plan; a tap with nothing to run says why in a toast, and a tap during a run reopens the sheet
- **States:**
  - loading - Reading the team mirrors
  - empty - No git projects in the projects folder
  - error - Could not read the team mirrors, with Retry
  - stale - a later read failed, Last read failed, showing the previous one
  - a row being checked says checking in place of its age, its refresh off
  - a row whose saved state is past its time keeps its words, with a neutral stale chip
  - a row not checked yet, or whose team repo could not be checked, says so with a neutral unknown chip
  - a row whose check request got no answer keeps its last words, with a check failed chip
- **Leads to:**
  - [Link team repo sheet](#codeteam-mirror-link-link-team-repo-sheet) (an unlinked row, or a linked row's kebab)
  - [Publish sheet](#codeteam-mirror-preview-publish-sheet) (a linked row)
  - [Publish all sheet](#codeteam-mirror-publish-all-publish-all-sheet) (Publish all)

### `code.team-mirror-publish-all` Publish all sheet

- **Root:** `data-surface`
- **Reach:** Publish all in Team mirrors, when a linked app is behind
- **Holds:**
  - one row per linked app found behind, with its planned action - the commits to publish and the team changes that will be replaced
  - a line saying replacing the team's changes overwrites commits other people made on the team repo, when any app has some
  - while running, each row's step chip (waiting, checking, publishing) and then its result (merged, up to date, request open, skipped or failed) with the reason, and a link to an open request
  - at the end, the totals per result naming their apps
  - Publish all, which reads Publishing while the run is out and Close once it ends
- **Does:**
  - one confirm runs every app in order - a fresh check, then a merging publish that replaces the team's changes
  - a privacy match or a scan that could not run skips that app, never published over, and the run goes on
  - a failure in one app does not stop the rest
  - closing mid-run leaves the run going, with a toast of the totals and Report when it ends; closing a finished run reads the list again

### `code.team-mirror-link` Link team repo sheet

- **Root:** `data-surface`
- **Reach:** an unlinked row in Team mirrors, or a linked row's kebab
- **Holds:**
  - the team repo URL, the branch, and the leave-out paths, one per line, a new link starting with LICENSE
  - the commit author, read from this computer's git config, or that it is not set, or that it could not be read and why
  - Test access and its result, Remove link for a saved link, Save link
- **Does:**
  - Test access reads the team repo without writing and names a wrong URL, a refused sign-in, an unreachable host or a missing branch
  - Save link keeps the link on this computer only, never in either repo
  - Remove link drops it

### `code.team-mirror-preview` Publish sheet

- **Root:** `data-surface`
- **Reach:** a linked row in Team mirrors
- **Holds:**
  - when the app's own copy is behind its origin, a line saying how many commits and to pull it, with Pull and preview again only for a clean fast-forward; when its origin could not be read, a line saying whether it is current is unknown; no Publish anyway while it is behind
  - how many files change, each marked added, changed or deleted
  - a Left out line naming the link's leave-out paths, when it has any
  - the commits since the last publish sent from this computer, or first publish, or previous publish point unknown
  - the privacy scan result, findings grouped by file with a count, each with its line number, rule and line, the match marked
  - when the findings can be overridden, a Publish anyway switch saying how many findings in how many files will go to the team repo
  - with no usable term list, one line naming the cause and the fix, and a How to write the list link
  - the team repo's own commits, when it has some, and a switch to replace them
  - the PR text drafted from the commit subjects, editable
  - a Merge after opening the PR switch, on by default
  - the publish button, Publish and merge or Open PR only, which reads Close once the publish has ended
  - under a disabled publish button, a line saying every reason it is off
- **Does:**
  - the publish button makes one commit on the team repo whose files equal the app's main minus its leave-out paths
  - where the host refuses the merge, the result says PR opened and links to it
  - where GitLab only schedules the merge, or the request's state cannot be read, the result says so with a link and nothing is recorded as published
  - with Publish anyway on, publishes over the reviewed findings; findings that changed since are shown afresh with the switch off
  - once a publish has merged or opened its request, Close closes the sheet; a publish that failed leaves the publish button
- **States:**
  - loading - Comparing with the team repo, then the step the preview is in
  - up to date - The team repo already matches this app, nothing to publish
  - blocked - the scan found personal data; publishing stays off until Publish anyway is on, or a match in the PR text is edited out
  - unknown - the scan could not run; publishing stays off, with no override
  - team changed - publishing stays off until the replace switch is on
  - identity unread - the git identity could not be read; the reason is shown and publishing stays off until a new preview reads it

### `code.history-sheet` History sheet

- **Root:** `data-surface`
- **Reach:** History in the Usage menu
- **Holds:**
  - a day, week or month grouping and a range of 30 days, 90 days, 6 months or a custom pair of days
  - tiles for lines added and removed, merge requests merged and issues opened and closed, each with a chart
  - a per-project table sortable by column
  - the data sources, each with its age, and the projects skipped for having no GitLab remote
  - Refresh and Done
- **Does:**
  - opens on the saved figures at once, however old, with a line saying when they were last refreshed, and makes no refresh, git or GitLab call
  - Refresh re-reads local git and GitLab for every project; a neutral toast counts them (Checking 3 of 26) while it runs, the sheet updates in place, and the toast ends on a summary such as Refreshed 25 of 26 with 1 skipped (no GitLab remote)
  - the summary toast takes the error style only when a read failed, and then names the projects it failed for; a skipped project never does
  - a column header sorts the project table
  - Done or the header close closes the sheet
- **States:**
  - loading - Reading the history, until the first answer
  - error - Could not read the history, with Retry, when no figure has loaded yet
  - stale - the last figures stay under a stale line when a later read fails
  - a source that was never read shows unknown, one whose last read failed shows stale, a project with no GitLab remote shows skipped; none of them is drawn as zero
  - a GitLab read that filled a page of 100 says older days may be incomplete
  - the By project card keeps its title on one line with the project count as a subtitle below it, down to a 360 px screen

### `code.changes-overlay` Changes overlay

- **Root:** `data-surface`
- **Reach:**
  - Show changes in the project menu
  - Changed files in a session menu
  - See changes on the Board's Leftover worktrees card, read-only
  - a file chip or the Edited N files card in Chat
- **Holds:**
  - a bar with the title, a kebab (Re-read, a type filter, and on a project Discard all) and Close
  - a search field over a long session list
  - the changed and untracked files with A, M and D badges and added and removed counts
  - on a project, a kebab at the end of each file row
  - a diff that loads the first time its row opens
- **Does:**
  - a project shows git's unified diff, tinted per line; a session shows each of its own edits in order, folded from the transcript
  - a session also lists files only git status shows it changed (a command wrote them), marked from git status, with git's diff
  - a project's files can be discarded, each after a confirmation; nothing here stages or commits, and a session's files are never discarded
- **States:**
  - empty - nothing changed
  - loading and error lines in a status strip
  - after a discard the list is read again and the Coding rows' dirty state refreshes; a refused discard leaves the list as it was and says why in a toast
- **Leads to:**
  - [Changed file menu](#codechanges-file-menu-changed-file-menu) (file kebab)
  - [Project changed file menu](#codechanges-row-menu-project-changed-file-menu) (project file row kebab)
  - [Changed files bar menu](#codechanges-bar-menu-changed-files-bar-menu) (bar kebab)

### `code.changes-file-menu` Changed file menu

- **Root:** `data-surface`
- **Reach:** a file row's kebab in the changes overlay
- **Holds:** Copy content, Copy diff, Copy path, Open on PC

### `code.changes-row-menu` Project changed file menu

- **Root:** `data-surface`
- **Reach:** the kebab at the end of a file row in a project's Show changes
- **Holds:**
  - Discard changes, for a tracked file (back to the last commit)
  - Delete file, for an untracked or newly added file (to the Recycle Bin)
- **Leads to:** [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Discard changes or Delete file)

### `code.changes-bar-menu` Changed files bar menu

- **Root:** `data-surface`
- **Reach:** the kebab in the bar of the Changed files overlay, on a session or a project
- **Holds:**
  - Re-read the transcript, or the working tree
  - a single choice of type, All files (the start), New only, Modified only or Deleted only; it narrows the list with the search field and the summary reads "M of N files"
  - on a project, Discard tracked changes, shown when there are untracked files too, and Discard all, untracked files included
- **States:**
  - the type choice resets when the overlay opens and survives a re-read
  - a type with no files shows the no-match block with a way back
- **Leads to:** [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (a Discard all choice)

## Terminal

The session overlay in its terminal mode - the live PTY, the composer under it, the menus on the bar.

```mermaid
flowchart LR
  s34["Session overlay"]
  s35["Terminal"]
  s36["Overlay session menu"]
  s37["Session usage sheet"]
  s38["Switch model sheet"]
  s39["Rename session"]
  s40["Links sheet"]
  s41["On-screen keys"]
  s42["Attach menu"]
  s18(["Sessions · Code"])
  s19(["Session menu · Code"])
  s21(["Projects · Code"])
  s43(["Chat pane · Chat"])
  s9(["Confirm dialog · Chrome"])
  s30(["Changes overlay · Code"])
  s78(["Running skill sessions · Team OS"])
  s103(["Session drawer · Board"])
  s136(["Composer keys · Keys and gestures"])
  s18 -->|"row tap"| s34
  s19 -->|"Links"| s40
  s19 -->|"Rename"| s39
  s21 -->|"row tap"| s34
  s34 -->|"Terminal mode"| s35
  s34 -->|"model chip"| s38
  s34 -->|"context ring"| s37
  s34 -->|"Chat mode"| s43
  s34 -->|"bar kebab"| s36
  s35 -->|"keys button"| s41
  s35 -->|"attach button"| s42
  s36 -->|"Download snapshot (Save file)"| s9
  s36 -->|"Rename"| s39
  s36 -->|"Links"| s40
  s36 -->|"Changed files"| s30
  s36 -->|"Stop and kill"| s9
  s78 -->|"a session row"| s34
  s103 -->|"Terminal"| s34
  s136 -->|"keys button"| s41
```

### `terminal.overlay` Session overlay

- **Root:** `data-surface`
- **Reach:** a session row, a project launch, the Board drawer's Terminal or Chat, a ?session= link
- **Holds:**
  - a bar with Back, the session title, the model chip, the context ring, the Terminal and Chat toggle and the session menu; on a phone the title has its own row above the rest, one line, ellipsized when long
  - the terminal host and its composer
  - a status strip
- **Does:**
  - Back closes the overlay
  - the toggle swaps Terminal and Chat without reconnecting
  - the title and the model chip follow the session while the overlay is open, in either mode
- **States:**
  - a session with no transcript reader offers no Chat
  - the model chip hides when the model is not known
  - the context ring always shows, with the percentage beside it; an unknown value is an empty muted ring labelled "–" whose tooltip says why (not reported yet, not since a compaction, a detached session)
  - a percentage the screen no longer shows stays for the session, drawn faded, until a compaction
  - a Copilot session whose footer shows its AI credits gets them in the label, such as 9% · 5.6 AIC; the credits drop one minute past a screen that shows none
- **Phone:** covers the page
- **Desktop:** docks beside the session list in the wide layout
- **Leads to:**
  - [Terminal](#terminalhost-terminal) (Terminal mode)
  - [Switch model sheet](#terminalmodel-sheet-switch-model-sheet) (model chip)
  - [Session usage sheet](#terminalcontext-sheet-session-usage-sheet) (context ring)
  - [Chat pane](#chatoverlay-chat-pane) (Chat mode)
  - [Overlay session menu](#terminalsession-menu-overlay-session-menu) (bar kebab)

### `terminal.host` Terminal

- **Root:** `data-surface`
- **Reach:** the Terminal side of the overlay toggle
- **Holds:**
  - the xterm screen
  - a Jump to latest button once scrolled back
  - the composer bar
  - a status strip and an activity line
- **Does:**
  - the page connects the PTY lazily and a reconnect redraws from the kept history
  - the screen follows its box, with the last row above the composer; it takes more rows when the box grows and pans when it shrinks
  - opening or returning to the terminal re-fits it to this screen when another device on the same session had resized it
  - a phone takes the terminal's size back when a desktop browser on the same session changed it, so its screen never stays garbled
- **Leads to:**
  - [On-screen keys](#terminalkeys-popover-on-screen-keys) (keys button)
  - [Attach menu](#terminalattach-menu-attach-menu) (attach button)

### `terminal.session-menu` Overlay session menu

- **Root:** `data-surface`
- **Reach:** the kebab on the overlay bar
- **Holds:**
  - Rename, Copy link, Download snapshot, Changed files, Links
  - in Chat mode Show or Hide steps, Show or Hide automatic, Load new and Reload
  - Compact, for a Copilot session
  - Stop and kill
- **Does:**
  - Compact sends /compact to the session and toasts the host's verdict
  - Copy link copies the provider's own session URL, else the launcher link, and the toast says which
  - Download snapshot reads the whole transcript, then offers one offline HTML file of the messages and replies, with a Chat and Terminal switch and a link back
- **Leads to:**
  - [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Download snapshot (Save file))
  - [Rename session](#terminalrename-dialog-rename-session) (Rename)
  - [Links sheet](#terminallinks-sheet-links-sheet) (Links)
  - [Changes overlay](#codechanges-overlay-changes-overlay) (Changed files)
  - [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Stop and kill)

### `terminal.context-sheet` Session usage sheet

- **Root:** `data-surface`
- **Reach:** the context ring in the session view's bar
- **Holds:**
  - the context window used, as a percentage or "–"
  - a note saying why the value is unknown, or that it is the last one seen
  - the AI credits used this session, only when a Copilot footer shows them
- **Does:** Done closes

### `terminal.model-sheet` Switch model sheet

- **Root:** `data-surface`
- **Reach:** the model chip in the session view's bar, shown for a Copilot session
- **Holds:**
  - a note saying the switch is for this session only and the Settings default stays
  - one row per model on the Copilot list, the current one checked
- **Does:**
  - a pick is refused at once when the session cannot switch; otherwise it is accepted at once, the chip shows it under way, and the server types Copilot's own /model for this session and waits for its event log to report the change
  - Done closes
- **States:**
  - a switch under way, the same after a reload, and never shown as done before Copilot's event log reported the model
  - a switch the server could not confirm leaves the old model showing and says why
  - a busy Copilot, unsent prompt text or an open menu refuses the switch before anything is typed

### `terminal.rename-dialog` Rename session

- **Root:** `data-surface`
- **Reach:** Rename in either session menu
- **Holds:**
  - a field whose blank value means the automatic title
  - Save

### `terminal.links-sheet` Links sheet

- **Root:** `data-surface`
- **Reach:** Links in either session menu
- **Holds:**
  - the artifacts and URLs the transcript mentioned, in groups Artifacts, GitHub, Servers and previews, Other
  - each group folded to its name and count, newest row first
  - a note on how far back the read reached with Read more
  - Done
- **Does:**
  - a row opens the link in a new tab and its copy button copies the URL
  - credential-looking query strings were already removed by the server

### `terminal.keys-popover` On-screen keys

- **Root:** `data-surface`
- **Reach:** the keys button in the composer
- **Holds:**
  - arrow keys, Esc, Tab, Enter and Space
  - sticky Shift and Ctrl, only one engaged at a time
- **Does:**
  - each key writes its escape sequence down the PTY input channel
  - the popover stays open across arrow and Tab taps
- **Why:** phone keyboards that lack these keys still need an agent's prompts to be navigable

### `terminal.attach-menu` Attach menu

- **Root:** `data-surface`
- **Reach:** the attach button on a composer
- **Holds:** Photo, Attach file (to context) and Attach large file (not read)
- **Does:**
  - an upload stores the file on the PC and puts its path in the message
  - several picks queue behind each other and show N of M
  - an attach that works adds its path to the message and shows no toast; a failed or cancelled one says so in a toast
- **Why:** the composer is shared by the terminal, Chat, the Board drawer and the answer sheet

## Chat

The session overlay in its chat mode - the same session read from the agent's own history.

```mermaid
flowchart LR
  s43["Chat pane"]
  s44["Agent question card"]
  s45["Turn cards and step lines"]
  s46["File chip menu"]
  s47["Folder view"]
  s48["Queued messages"]
  s49["Image lightbox"]
  s50["HTML viewer"]
  s34(["Session overlay · Terminal"])
  s30(["Changes overlay · Code"])
  s103(["Session drawer · Board"])
  s34 -->|"Chat mode"| s43
  s43 -->|"queued chip"| s48
  s43 -->|"image thumbnail"| s49
  s43 -->|"tap a file chip"| s46
  s43 -->|"tap a folder chip"| s47
  s43 -->|"HTML document card"| s50
  s43 -->|"a finished turn"| s45
  s43 -->|"an agent question"| s44
  s45 -->|"file row"| s30
  s45 -->|"tap a file chip"| s46
  s46 -->|"Open an image"| s49
  s46 -->|"Open a text, Markdown or HTML file"| s50
  s46 -->|"Show changes"| s30
  s47 -->|"Open a file or image"| s50
  s103 -->|"Chat"| s43
```

### `chat.overlay` Chat pane

- **Root:** `data-surface`
- **Reach:**
  - the Chat side of the overlay toggle
  - Open in Chat
- **Holds:**
  - the transcript, newest page first, with Load older
  - each message's time, the clock today, Yesterday and the clock, else the date
  - a Latest button once scrolled up
  - the queued-messages chip
  - the composer
- **Does:**
  - the agent's replies and the user's prompts show expanded and everything else folds into one step line per run
  - hover or long-press a message's time shows its full date and time
- **States:**
  - empty, loading and error lines in the transcript state strip
  - a detached session has no terminal, so a note says delivery is typed into the PC console and not confirmed
- **Leads to:**
  - [Queued messages](#chatqueued-sheet-queued-messages) (queued chip)
  - [Image lightbox](#chatlightbox-image-lightbox) (image thumbnail)
  - [File chip menu](#chatfile-menu-file-chip-menu) (tap a file chip)
  - [Folder view](#chatfolder-view-folder-view) (tap a folder chip)
  - [HTML viewer](#chathtml-viewer-html-viewer) (HTML document card)
  - [Turn cards and step lines](#chatturn-cards-turn-cards-and-step-lines) (a finished turn)
  - [Agent question card](#chatquestion-card-agent-question-card) (an agent question)

### `chat.question-card` Agent question card

- **Root:** `data-surface`
- **Reach:** the agent called ask_user
- **Holds:**
  - the question with its fields, each with numbered options and a typed answer, or a text or number box
  - a Submit button for anything but a lone single choice
- **Does:**
  - tapping an option answers a lone single-choice question at once
  - the answer is typed into Copilot's form in the terminal, and Enter goes in only once the screen shows it
  - an Enter the form ignores is pressed once more, and a failure says whether the answer was partly sent or not accepted
  - the card locks until the agent's answer lands in the transcript, then shows what was picked
- **States:**
  - answered, declined and cancelled questions are plain history with nothing to tap
  - a question the card cannot represent, or one in a detached session, says where to answer it

### `chat.turn-cards` Turn cards and step lines

- **Root:** none — rows in the transcript list, drawn by the transcript renderer without a root of their own.
- **Reach:** every finished turn
- **Holds:**
  - the Edited N files card with a total and one row per file, showing the first few and Show N more
  - file chips in a reply
  - one step line per run of tool calls, opening item by item
  - a divider row that folds turns nobody typed
- **Does:**
  - a file row or the card header opens the changes overlay
  - a tap on a file chip opens its menu
- **Leads to:**
  - [Changes overlay](#codechanges-overlay-changes-overlay) (file row)
  - [File chip menu](#chatfile-menu-file-chip-menu) (tap a file chip)

### `chat.file-menu` File chip menu

- **Root:** `data-surface`
- **Reach:** tap a file chip in a reply, for a file the session edited or a path under the session's folder, a worktree of it, a scratch folder or the machine's temp folder
- **Holds:**
  - the file's full path, or why it can't be opened, as the header
  - Open, for an image, PDF, text, Markdown or HTML file
  - Download
  - Show changes, only for a file the session edited
  - Copy path
- **Does:** read-only; nothing here writes, renames or deletes
- **States:** a path out of reach, missing or secret shows a muted chip; its menu greys Open and Download and says why
- **Leads to:**
  - [Image lightbox](#chatlightbox-image-lightbox) (Open an image)
  - [HTML viewer](#chathtml-viewer-html-viewer) (Open a text, Markdown or HTML file)
  - [Changes overlay](#codechanges-overlay-changes-overlay) (Show changes)

### `chat.folder-view` Folder view

- **Root:** `data-surface`
- **Reach:** tap a folder chip in a reply, for a folder under the session's folder, a worktree of it, a scratch folder or the machine's temp folder
- **Holds:**
  - the folder's name, an Up button and its full path
  - one row per entry, folders first, then files, each with size and date and a copy button
  - a line saying how many entries are hidden or past the 500 shown
  - one primary button, Open in Explorer on the launcher's own computer, else Copy path
- **Does:**
  - tap a sub-folder to enter it; Up returns, never above the chip's folder
  - tap a viewable file to read it in the viewer (a PDF in a new tab)
  - tap a file marked not viewable to be told why
  - the phone's back gesture closes the view
  - read-only; nothing here writes, renames or deletes
- **States:**
  - loading and empty are one status block each; a failed read says why and offers Retry
  - a binary, over-cap or secret-holding file is refused with a message
  - on the launcher's own computer the copy button for the folder moves to the path bar
- **Leads to:** [HTML viewer](#chathtml-viewer-html-viewer) (Open a file or image)

### `chat.queued-sheet` Queued messages

- **Root:** `data-surface`
- **Reach:** the queued chip in the Chat pane
- **Holds:**
  - the messages the session holds that the agent has not taken yet
  - a Discard on each
  - Done
- **States:** empty - The agent has taken everything

### `chat.lightbox` Image lightbox

- **Root:** `data-surface`
- **Reach:** a transcript thumbnail
- **Holds:** the full-size image and a close button
- **Does:** a tap anywhere dismisses it

### `chat.html-viewer` HTML viewer

- **Root:** `data-surface`
- **Reach:**
  - a sent HTML document's card
  - tap a viewable file or image in the folder view
- **Holds:**
  - the file name, a close button, the document or an image, and a Download link
  - Copy buttons for a text file (Copy raw and Copy rendered for Markdown, one Copy for HTML or plain text)
- **Does:**
  - the document shows without scripts, in a frame with an empty sandbox
  - a copy puts the file's source (or the rendered Markdown, as rich text where the clipboard allows) on the clipboard and says Copied, or says why it could not
- **Why:** an HTML document never renders same-origin or scriptable

## Screen

The PC's desktop, live, behind the terminal's passkey gate.

```mermaid
flowchart LR
  s51["Screen view"]
  s52["Paste to PC sheet"]
  s53["Quality sheet"]
  s54["Readout"]
  s2(["PC load sheet · Chrome"])
  s135(["Screen view keys · Keys and gestures"])
  s2 -->|"Screen View live"| s51
  s51 -->|"Quality"| s53
  s51 -->|"Paste to PC"| s52
  s51 -->|"readout switch"| s54
  s135 -->|"Screen view"| s51
```

### `screen.view` Screen view

- **Root:** `data-surface`
- **Reach:** View live in the PC load sheet
- **Holds:**
  - the live frame of the PC's desktop
  - modes View, Control, Touch and Trackpad
  - a keyboard button, a quality button and a handle that shows or hides the controls
  - a keys bar with Esc, Tab, Ctrl, Alt, Win, Del, the F keys, Task Mgr, Paste to PC and Paste plus Ctrl+V
- **Does:**
  - the server sends a frame only when the screen changes, so a still picture is a quiet socket
  - capture runs only while a viewer is connected
- **States:** reconnecting and unavailable states
- **Phone:** opens full screen
- **Desktop:** pops out into its own window, /?screen=1
- **Leads to:**
  - [Quality sheet](#screenquality-sheet-quality-sheet) (Quality)
  - [Paste to PC sheet](#screenpaste-sheet-paste-to-pc-sheet) (Paste to PC)
  - [Readout](#screenreadout-readout) (readout switch)

### `screen.paste-sheet` Paste to PC sheet

- **Root:** `data-surface`
- **Reach:** Paste to PC when the phone does not let the page read its clipboard
- **Holds:** a text box and Send to PC

### `screen.quality-sheet` Quality sheet

- **Root:** `data-surface`
- **Reach:** the Quality button in the Screen view
- **Holds:**
  - the quality choices
  - the Readout switch
  - Done

### `screen.readout` Readout

- **Root:** none — a line drawn inside the Screen view while the Readout switch is on.
- **Reach:** the Readout switch in the quality sheet
- **Holds:** frames a second, data a second, the average frame size and the time from confirming to the picture

## Apps

```mermaid
flowchart LR
  s55["Apps tab"]
  s56["Running"]
  s57["Running app menu"]
  s58["Other ports card"]
  s59["Other ports sheet"]
  s60["Listener menu"]
  s61["Apps list"]
  s62["App menu"]
  s63["Rename"]
  s64["New entries sheet"]
  s65["Trays"]
  s66["Mini apps"]
  s0(["Primary navigation · Chrome"])
  s9(["Confirm dialog · Chrome"])
  s0 -->|"Apps"| s55
  s55 -->|"Running"| s56
  s55 -->|"Other ports"| s58
  s55 -->|"Apps"| s61
  s55 -->|"Trays"| s65
  s55 -->|"Mini apps"| s66
  s56 -->|"row kebab"| s57
  s56 -->|"Other ports"| s59
  s57 -->|"Stop"| s9
  s58 -->|"row kebab"| s60
  s59 -->|"row kebab"| s60
  s60 -->|"Stop process"| s9
  s61 -->|"row kebab"| s62
  s61 -->|"Scan for new apps"| s64
  s62 -->|"Rename"| s63
```

### `apps.tab` Apps tab

- **Root:** `data-surface`
- **Reach:** the Apps tab
- **Holds:**
  - the tab header
  - Running, Other ports, Apps, Trays and Mini apps cards
- **Leads to:**
  - [Running](#appsrunning-running) (Running)
  - [Other ports card](#appsother-ports-card-other-ports-card) (Other ports)
  - [Apps list](#appsapps-apps-list) (Apps)
  - [Trays](#appstrays-trays) (Trays)
  - [Mini apps](#appsmini-apps-mini-apps) (Mini apps)

### `apps.running` Running

- **Root:** `data-surface`
- **Reach:** the first card on the Apps tab
- **Holds:**
  - one row per app launched from here, with a kebab
  - an Other ports row that opens the sheet
  - an idle line and the note Only apps launched from here appear
- **States:**
  - empty - Nothing launched from here is running, with Show apps
  - an error line in a status strip
  - on another device, a row for an app listening on this PC alone says this PC only, greyed out with no Copy URL
- **Leads to:**
  - [Running app menu](#appsrunning-menu-running-app-menu) (row kebab)
  - [Other ports sheet](#appsother-ports-sheet-other-ports-sheet) (Other ports)

### `apps.running-menu` Running app menu

- **Root:** `data-surface`
- **Reach:** a running app's kebab
- **Holds:**
  - a header line with the process id
  - Copy URL and Stop
- **Leads to:** [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Stop)

### `apps.other-ports-card` Other ports card

- **Root:** `data-surface`
- **Reach:** the Apps tab in the wide layout
- **Holds:** the listeners on common app ports that this launcher did not start
- **Phone:** the Other ports row in Running opens the same list as a sheet
- **Desktop:** a card beside the lists
- **Leads to:** [Listener menu](#appslistener-menu-listener-menu) (row kebab)

### `apps.other-ports-sheet` Other ports sheet

- **Root:** `data-surface`
- **Reach:** the Other ports row in the Running card
- **Holds:**
  - the listeners
  - Check again
- **States:**
  - empty - Nothing running on common app ports; the launcher itself is not listed
  - on another device, a listener on this PC alone says this PC only, with Open and Copy URL greyed out
  - the session host reads as "Session host", never as the launcher or with this PC only, and with Open and Copy URL greyed out
- **Leads to:** [Listener menu](#appslistener-menu-listener-menu) (row kebab)

### `apps.listener-menu` Listener menu

- **Root:** `data-surface`
- **Reach:** a listener row's kebab
- **Holds:** Open, Copy URL and Stop process in the danger tone
- **Leads to:** [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Stop process)

### `apps.apps` Apps list

- **Root:** `data-surface`
- **Reach:** the Apps card
- **Holds:**
  - a filter box
  - one row per registered app, each with a kind and a kebab
  - the Scan for new apps row
- **States:**
  - empty - No apps registered yet, with Scan for apps
  - filtered to nothing - No apps match the filter, with Clear filter
  - an error line in a status strip
- **Leads to:**
  - [App menu](#appsapp-menu-app-menu) (row kebab)
  - [New entries sheet](#appsscan-sheet-new-entries-sheet) (Scan for new apps)

### `apps.app-menu` App menu

- **Root:** `data-surface`
- **Reach:** an app row's kebab
- **Holds:** Launch visible, Open link, Copy URL, Rename, Copy path
- **Leads to:** [Rename](#appsrename-dialog-rename) (Rename)

### `apps.rename-dialog` Rename

- **Root:** `data-surface`
- **Reach:** Rename in the app menu
- **Holds:** a field and Save
- **Why:** one dialog serves every rename on the Apps tab

### `apps.scan-sheet` New entries sheet

- **Root:** `data-surface`
- **Reach:** Scan for new apps, or the empty state's action
- **Holds:**
  - the entries the scan found, grouped, each selectable
  - Add selected
- **Does:** Add selected writes the chosen rows to the registry

### `apps.trays` Trays

- **Root:** `data-surface`
- **Reach:** the Trays card, closed by default
- **Holds:**
  - one row per sister tray found, with a switch for starting with the launcher
  - the note that switched trays start with App Launcher Lite
- **States:** empty - No sister trays found yet, with Scan for trays

### `apps.mini-apps` Mini apps

- **Root:** `data-surface`
- **Reach:** the Mini apps card
- **Holds:** one row per mini app with a start-on-launch switch
- **States:**
  - hidden until the server reports a mini-apps folder
  - empty - No mini apps found yet, with Scan for mini apps

## Jobs

```mermaid
flowchart LR
  s67["Jobs tab"]
  s68["Next up"]
  s69["Schedule sheet"]
  s70["This week"]
  s71["Jobs list"]
  s72["Sort and filter"]
  s73["Job menu"]
  s74["Job sheet"]
  s75["Run job"]
  s76["Add or edit job"]
  s0(["Primary navigation · Chrome"])
  s9(["Confirm dialog · Chrome"])
  s0 -->|"Jobs"| s67
  s67 -->|"Next up"| s68
  s67 -->|"Jobs"| s71
  s67 -->|"wide layout"| s70
  s68 -->|"Next up title"| s69
  s71 -->|"filters"| s72
  s71 -->|"Add job"| s76
  s71 -->|"row tap"| s74
  s71 -->|"row kebab"| s73
  s73 -->|"Run now"| s75
  s73 -->|"Edit"| s76
  s73 -->|"Remove"| s9
  s74 -->|"Run now"| s75
```

### `jobs.tab` Jobs tab

- **Root:** `data-surface`
- **Reach:** the Jobs tab
- **Holds:**
  - the tab header
  - the Next up card
  - the Jobs card
- **Desktop:** the detail pane's resting state is the This week schedule
- **Leads to:**
  - [Next up](#jobsnext-up-next-up) (Next up)
  - [Jobs list](#jobslist-jobs-list) (Jobs)
  - [This week](#jobsweek-this-week) (wide layout)

### `jobs.next-up` Next up

- **Root:** `data-surface`
- **Reach:** the top card on the Jobs tab
- **Holds:**
  - the next scheduled runs
  - a button on its title that opens the schedule
- **States:** placeholder rows while loading, and empty and error lines
- **Leads to:** [Schedule sheet](#jobsagenda-sheet-schedule-sheet) (Next up title)

### `jobs.agenda-sheet` Schedule sheet

- **Root:** `data-surface`
- **Reach:** the Next up title
- **Holds:**
  - the schedule over the coming days
  - Done

### `jobs.week` This week

- **Root:** `data-surface`
- **Reach:** the Jobs tab in the wide layout with no job open
- **Holds:** the week's runs

### `jobs.list` Jobs list

- **Root:** `data-surface`
- **Reach:** the Jobs card
- **Holds:**
  - a search box over jobs and run output, a filters button and an add button
  - one row per job with its last status, a spark of recent runs and a kebab
- **States:**
  - loading - Loading jobs
  - empty - No jobs registered yet, with Add job
  - no match - No jobs or run output match the search, with Clear search
- **Leads to:**
  - [Sort and filter](#jobssort-sheet-sort-and-filter) (filters)
  - [Add or edit job](#jobsjob-dialog-add-or-edit-job) (Add job)
  - [Job sheet](#jobsjob-sheet-job-sheet) (row tap)
  - [Job menu](#jobsjob-menu-job-menu) (row kebab)

### `jobs.sort-sheet` Sort and filter

- **Root:** `data-surface`
- **Reach:** the filters button in the jobs search
- **Holds:**
  - Sort by Next run or A to Z
  - Clear and Done

### `jobs.job-menu` Job menu

- **Root:** `data-surface`
- **Reach:** a job row's kebab
- **Holds:** Run now, Pause or Resume, Dry-run check, Edit, Remove in the danger tone
- **Leads to:**
  - [Run job](#jobsrun-dialog-run-job) (Run now)
  - [Add or edit job](#jobsjob-dialog-add-or-edit-job) (Edit)
  - [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Remove)

### `jobs.job-sheet` Job sheet

- **Root:** `data-surface`
- **Reach:** a job row's tap
- **Holds:**
  - the job's name, schedule and latest runs with their output
  - Run now
- **Leads to:** [Run job](#jobsrun-dialog-run-job) (Run now)

### `jobs.run-dialog` Run job

- **Root:** `data-surface`
- **Reach:** Run now from the menu or the sheet
- **Holds:**
  - a field for each declared parameter
  - a Dry run switch
  - Run
- **Does:** a dry run asks scripts that support it to skip their side effects

### `jobs.job-dialog` Add or edit job

- **Root:** `data-surface`
- **Reach:** the add button, Add job in the empty state, Edit in the job menu
- **Holds:**
  - name, kind, the script file or inline body or HTTP check fields, arguments
  - a schedule with its type fields, cooldown and exclusive group
  - switch for Require confirmation
  - the run-on-success and run-on-failure chains, parameters and a webhook
  - Save anyway and Add and verify
- **Does:**
  - the fields shown follow the kind and the schedule type
  - Add and verify checks the script before saving; Save anyway skips that check
- **States:** a verification failure keeps the dialog open with the reason

## Team OS

```mermaid
flowchart LR
  s77["Team OS tab"]
  s78["Running skill sessions"]
  s79["Skills"]
  s80["Skill model menu"]
  s81["Skill menu"]
  s82["Skill sheet"]
  s83["Conversation history"]
  s84["Conversation menu"]
  s85["Skill file"]
  s86["Weekly recap"]
  s0(["Primary navigation · Chrome"])
  s34(["Session overlay · Terminal"])
  s124(["Folders sheet · Settings"])
  s9(["Confirm dialog · Chrome"])
  s0 -->|"Team"| s77
  s77 -->|"Running"| s78
  s77 -->|"Skills"| s79
  s77 -->|"Weekly recap"| s86
  s78 -->|"a session row"| s34
  s79 -->|"model picker"| s80
  s79 -->|"row kebab"| s81
  s79 -->|"Open Settings"| s124
  s81 -->|"History"| s83
  s81 -->|"Read"| s82
  s81 -->|"Start with arguments, a one-line field sent after the skill's command and refused when it holds a line break, more than 300 characters or a shell symbol"| s9
  s82 -->|"a file"| s85
  s83 -->|"a row's kebab"| s84
  s83 -->|"a row's tap, or Read"| s85
  s84 -->|"Read"| s85
  s84 -->|"Rename, a name field that keeps the date"| s9
  s85 -->|"Delete log"| s9
```

### `team.tab` Team OS tab

- **Root:** `data-surface`
- **Reach:** the Team tab
- **Holds:**
  - the tab header
  - the Running card while a skill session is up
  - the Skills card
  - the Weekly recap card
- **Leads to:**
  - [Running skill sessions](#teamrunning-running-skill-sessions) (Running)
  - [Skills](#teamskills-skills) (Skills)
  - [Weekly recap](#teamrecap-weekly-recap) (Weekly recap)

### `team.running` Running skill sessions

- **Root:** `data-surface`
- **Reach:** the Running card, shown only while a skill session is up
- **Holds:**
  - one row per live skill session, titled with the skill and the first words of its request
  - a needs-you chip on a session waiting for a reply
- **States:** hidden while no skill session is up
- **Leads to:** [Session overlay](#terminaloverlay-session-overlay) (a session row)

### `team.skills` Skills

- **Root:** `data-surface`
- **Reach:** the Skills card
- **Holds:**
  - a model picker for the launched skill
  - the launch toolbar
  - a filter box
  - one row per skill found under the Team OS folder, pinned skills first and then the most recently launched, each with a pin star, a last-launched line (which also says when the last conversation is gone from this PC), a green badge and a running count while it has a live session, and a kebab
- **States:**
  - two-sources - with two or more skill sources, one fold per source named for it with its skill count, each holding that source's rows; a source with no skills says so in its fold
  - empty - No team-os skills found (names .github/skills), with an Open Settings action that opens the Folders sheet
  - filtered to nothing - No skills match the filter, with Clear filter
  - an error line in a status strip
- **Leads to:**
  - [Skill model menu](#teammodel-menu-skill-model-menu) (model picker)
  - [Skill menu](#teamskill-menu-skill-menu) (row kebab)
  - [Folders sheet](#settingsfolders-folders-sheet) (Open Settings)

### `team.model-menu` Skill model menu

- **Root:** `data-surface`
- **Reach:** the model picker above the skills
- **Holds:** Default and every model Settings offers

### `team.skill-menu` Skill menu

- **Root:** `data-surface`
- **Reach:** a skill row's kebab
- **Holds:** Resume last conversation (shown once the skill has been launched from the app; greyed with the reason when that conversation is gone from this PC or could not be checked), Start new session, Start with arguments, Pick a session, Pin to top or Unpin, History, Read
- **Leads to:**
  - [Conversation history](#teamhistory-sheet-conversation-history) (History)
  - [Skill sheet](#teamskill-sheet-skill-sheet) (Read)
  - [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Start with arguments, a one-line field sent after the skill's command and refused when it holds a line break, more than 300 characters or a shell symbol)

### `team.skill-sheet` Skill sheet

- **Root:** `data-surface`
- **Reach:** Read in the skill menu
- **Holds:**
  - the skill's files
  - Done
- **Leads to:** [Skill file](#teamdoc-sheet-skill-file) (a file)

### `team.history-sheet` Conversation history

- **Root:** `data-surface`
- **Reach:** History in the skill menu
- **Holds:**
  - a search box over the skill's captured conversations (title, summary, file name and text)
  - one row per conversation, newest first - its title, date, archived or read only, and a summary line when the capture pipeline wrote one
  - Done
- **States:**
  - loading - Reading conversations
  - no conversations folder - the skill keeps none, so there is nothing to show
  - empty - nothing captured yet, or nothing matches the search
  - error - the read failed, or this connection is not private-network and passkey enrolled
  - more than 100 conversations - the newest 100 are listed, with a line saying so
- **Leads to:**
  - [Conversation menu](#teamhistory-menu-conversation-menu) (a row's kebab)
  - [Skill file](#teamdoc-sheet-skill-file) (a row's tap, or Read)

### `team.history-menu` Conversation menu

- **Root:** `data-surface`
- **Reach:** a conversation row's kebab
- **Holds:** Resume (greyed with the reason when the capture is not Copilot's or its session is no longer on this PC), Read, Rename
- **Leads to:**
  - [Skill file](#teamdoc-sheet-skill-file) (Read)
  - [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Rename, a name field that keeps the date)

### `team.doc-sheet` Skill file

- **Root:** `data-surface`
- **Reach:**
  - a file in the skill sheet
  - a conversation in the history sheet
- **Holds:**
  - the file's text
  - Rename log and Delete log for a log file
  - Done
- **Leads to:** [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Delete log)

### `team.recap` Weekly recap

- **Root:** `data-surface`
- **Reach:** under the Skills card
- **Holds:** the weekly recap rows
- **States:** hidden until there is a recap

## Board

```mermaid
flowchart LR
  s87["Board tab"]
  s88["Project combo list"]
  s89["Backlog"]
  s90["Start with menu"]
  s91["Issue menu"]
  s92["Overnight since 22:00"]
  s93["Since you last looked"]
  s94["Chief's plan"]
  s95["Plan note"]
  s96["Bot's turn"]
  s97["Finished sessions"]
  s98["Playbooks card"]
  s99["Playbook row menu"]
  s100["Start with a playbook sheet"]
  s101["Leftover worktrees card"]
  s102["Your turn"]
  s103["Session drawer"]
  s104["Drawer steer row"]
  s105["Drawer menu"]
  s106["Answer the chief"]
  s107["MRs and jobs"]
  s108["Done today"]
  s109["File a fix sheet"]
  s0(["Primary navigation · Chrome"])
  s9(["Confirm dialog · Chrome"])
  s30(["Changes overlay · Code"])
  s34(["Session overlay · Terminal"])
  s43(["Chat pane · Chat"])
  s0 -->|"Board"| s87
  s87 -->|"the morning card"| s92
  s87 -->|"project combo"| s88
  s87 -->|"Backlog"| s89
  s87 -->|"Since you last looked"| s93
  s87 -->|"Chief's plan"| s94
  s87 -->|"Bot's turn"| s96
  s87 -->|"Playbooks"| s98
  s87 -->|"Leftover worktrees"| s101
  s87 -->|"Your turn"| s102
  s87 -->|"MRs and jobs"| s107
  s87 -->|"Done today"| s108
  s89 -->|"Start with"| s90
  s89 -->|"row kebab"| s91
  s91 -->|"Start with playbook"| s100
  s92 -->|"Answer"| s106
  s92 -->|"merged, failed or jobs failed"| s108
  s92 -->|"pipelines red"| s107
  s92 -->|"sessions running"| s96
  s94 -->|"a row's note"| s95
  s94 -->|"questions"| s106
  s96 -->|"row tap"| s103
  s96 -->|"Finished fold"| s97
  s97 -->|"row tap"| s103
  s98 -->|"the kebab on a playbook"| s99
  s99 -->|"Delete"| s9
  s101 -->|"See changes"| s30
  s101 -->|"Remove"| s9
  s102 -->|"session row"| s103
  s102 -->|"Answer"| s106
  s103 -->|"the steer row"| s104
  s103 -->|"kebab"| s105
  s103 -->|"Terminal"| s34
  s103 -->|"Chat"| s43
  s104 -->|"Restart"| s9
  s105 -->|"Stop"| s9
  s108 -->|"File a fix"| s109
```

### `board.tab` Board tab

- **Root:** `data-surface`
- **Reach:**
  - the Board tab
  - a ?board= deep link
- **Holds:**
  - the tab header
  - a project combo, Refresh and Collapse all
  - the Overnight since 22:00 card, when one is offered
  - the lanes Backlog, Since you last looked, Chief's plan, Bot's turn, Your turn, MRs and jobs and Done today
- **Does:**
  - Refresh runs glab for GitLab issues, merge requests and what finished today
  - the project combo narrows every lane to one repository
- **States:** a status strip and a fetch-state strip, each hidden until there is something to say
- **Desktop:** the Board spans the whole width right of the rail; the cards sit in columns at least 340px wide, and the ones that do not fit wrap, Backlog keeping the first column; adjacent cards are one gap apart, across and down
- **Leads to:**
  - [Overnight since 22:00](#boarddigest-overnight-since-2200) (the morning card)
  - [Project combo list](#boardrepo-menu-project-combo-list) (project combo)
  - [Backlog](#boardbacklog-backlog) (Backlog)
  - [Since you last looked](#boardjournal-since-you-last-looked) (Since you last looked)
  - [Chief's plan](#boardchief-plan-chiefs-plan) (Chief's plan)
  - [Bot's turn](#boardbots-turn-bots-turn) (Bot's turn)
  - [Playbooks card](#boardplaybooks-playbooks-card) (Playbooks)
  - [Leftover worktrees card](#boardworktrees-leftover-worktrees-card) (Leftover worktrees)
  - [Your turn](#boardyour-turn-your-turn) (Your turn)
  - [MRs and jobs](#boardmrs-jobs-mrs-and-jobs) (MRs and jobs)
  - [Done today](#boarddone-done-today) (Done today)

### `board.repo-menu` Project combo list

- **Root:** `data-surface`
- **Reach:** typing in or focusing the project box
- **Holds:** the repositories that match, and a clear button on the box
- **States:** the box reads All projects when nothing is chosen

### `board.backlog` Backlog

- **Root:** `data-surface`
- **Reach:** the Backlog lane
- **Holds:**
  - a count and a Start with model picker
  - issue rows grouped in buckets, each with a kebab
- **Does:** Start and YOLO on a row use the picked model
- **States:** empty and error lines
- **Leads to:**
  - [Start with menu](#boardmodel-menu-start-with-menu) (Start with)
  - [Issue menu](#boardissue-menu-issue-menu) (row kebab)

### `board.model-menu` Start with menu

- **Root:** `data-surface`
- **Reach:** the Start with picker in the Backlog
- **Holds:** Default and every model Settings offers

### `board.issue-menu` Issue menu

- **Root:** `data-surface`
- **Reach:** a Backlog row's kebab
- **Holds:** YOLO (start and ship), Start with playbook once a playbook exists, Open on GitLab, Copy link
- **Leads to:** [Start with a playbook sheet](#boardplaybook-start-start-with-a-playbook-sheet) (Start with playbook)

### `board.digest` Overnight since 22:00

- **Root:** `data-surface`
- **Reach:** the card at the top of the Board, from 05:00 local after a night with something in it, until it is read
- **Holds:**
  - counts of merged and failed journal entries and failed Jobs since 22:00, red pipelines and running sessions
  - a For you list, one line per unanswered chief question and waiting owner check
  - an Answer (n) button and a Dismiss button
- **Does:**
  - tap merged, failed or jobs failed opens that group at the foot of Done today; tap pipelines red opens MRs and jobs; tap sessions opens Bot's turn; each tap clears the project filter
  - Answer opens the answer sheet on the first waiting decision, counting what that sheet will ask
  - Dismiss, or a submitted answer sheet, hides the card on every device until the next morning
- **States:**
  - a source that could not be read shows ? in its count with the reason under the counts, never zero
  - a night with nothing new: no card
- **Leads to:**
  - [Answer the chief](#boardanswer-sheet-answer-the-chief) (Answer)
  - [Done today](#boarddone-done-today) (merged, failed or jobs failed)
  - [MRs and jobs](#boardmrs-jobs-mrs-and-jobs) (pipelines red)
  - [Bot's turn](#boardbots-turn-bots-turn) (sessions running)

### `board.journal` Since you last looked

- **Root:** `data-surface`
- **Reach:** a card above Chief's plan
- **Holds:**
  - the chief's journal entries, new ones first
  - an auto chip on an entry the autopilot wrote, auto · dry run on one that only says what it would do; the chief's own entries wear none
- **Does:**
  - on screen for a few seconds, the card stamps the last look on the server by itself and keeps its entries until the Board tab is left
  - a message to the chief or a submitted answer sheet stamps it too and clears the card at once
- **States:**
  - hidden when there is no journal file
  - a journal that cannot be read is one muted line, never a toast
  - with no new entry the card shows one line and no button

### `board.chief-plan` Chief's plan

- **Root:** `data-surface`
- **Reach:** the card under Backlog
- **Holds:**
  - the chief's lanes, its queue and what waits on the owner, for the repos of the GitLab group only
  - a question row's text, issue ref and the day it was asked, on one line on a phone and two on the desktop
  - Checking GitLab… on a row whose repo the first GitLab refresh has yet to check against the group
  - group unknown on a row whose repo could not be checked against the group, with the reason as a line under the plan's age
  - Clear merged
  - a row's note, when it has one
  - a queued row a trigger added says which one, by label, by red CI or by schedule
  - a Sent answers group, a row per answer sent from the Board until it lands, the same on every device
- **Does:**
  - Retry on a failed sent answer resends that answer alone
  - Dismiss on a not confirmed or failed sent answer drops its row and sends nothing
- **Leads to:**
  - [Plan note](#boardplan-note-sheet-plan-note) (a row's note)
  - [Answer the chief](#boardanswer-sheet-answer-the-chief) (questions)

### `board.plan-note-sheet` Plan note

- **Root:** `data-surface`
- **Reach:** a plan row that carries a note
- **Holds:**
  - the row's title, repo and number, model and status
  - the note in full
  - Open on GitLab when the row links to an issue
- **Why:** a phone has no hover, so the note is read in a sheet

### `board.bots-turn` Bot's turn

- **Root:** `data-surface`
- **Reach:** the lane under Chief's plan
- **Holds:**
  - live sessions that are working or about to be, one row each, counted in the lane's summary
  - on a Copilot worker's row, its issue as the title, its state as a chip, one line on what it is doing and a merge request link when the lane has one
- **Does:**
  - a row opens the drawer
  - the merge request link opens the merge request in a new tab
- **States:**
  - empty line
  - a row whose line could not be established reads no summary, never an older turn's words
- **Leads to:**
  - [Session drawer](#boarddrawer-session-drawer) (row tap)
  - [Finished sessions](#boardfinished-group-finished-sessions) (Finished fold)

### `board.finished-group` Finished sessions

- **Root:** `data-surface`
- **Reach:** the Finished fold at the bottom of Bot's turn, shown only while a session is finished
- **Holds:** sessions that finished or sat idle for two hours, one row each, outside the lane's count
- **Does:**
  - the fold opens and shuts, shut by default
  - a row opens the drawer
- **States:** hidden while no session is finished
- **Leads to:** [Session drawer](#boarddrawer-session-drawer) (row tap)

### `board.playbooks` Playbooks card

- **Root:** `data-surface`
- **Reach:** the card under Bot's turn, once a playbook is saved from a Done row
- **Holds:** each playbook's name, the issue it came from and when it was last used
- **Does:** tap a playbook shows its brief text
- **Leads to:** [Playbook row menu](#boardplaybook-menu-playbook-row-menu) (the kebab on a playbook)

### `board.playbook-menu` Playbook row menu

- **Root:** `data-surface`
- **Reach:** the kebab on a playbook in the Playbooks card
- **Holds:**
  - Rename
  - Delete
- **Leads to:** [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Delete)

### `board.playbook-start` Start with a playbook sheet

- **Root:** `data-surface`
- **Reach:** Start with playbook in a Backlog row's menu, once a playbook exists
- **Holds:**
  - a playbook picker
  - the chosen playbook's brief, editable
  - a Start button
- **Does:** Start launches the lane with the edited brief and marks the playbook as used

### `board.worktrees` Leftover worktrees card

- **Root:** `data-surface`
- **Reach:** the card under Bot's turn, on the installed launcher's Board; a worktree or gate instance never sweeps and has none
- **Holds:**
  - a count, and a line saying finished ones are removed automatically when a lane closes
  - each leftover with its repo and issue, what it holds and why it is still there, an Unknown chip when the sweep could not judge it
  - See changes, Keep and Remove on each row
- **Does:**
  - See changes opens its changed files, read-only
  - Keep hides the row until the worktree changes
  - Remove asks again, naming what is lost, then removes it through the Copilot folder's safe helper
- **States:**
  - not checked yet, unavailable and unknown show a dash and say why, never zero
  - a tree that changed or is in use is not removed, and a toast says why
- **Leads to:**
  - [Changes overlay](#codechanges-overlay-changes-overlay) (See changes)
  - [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Remove)

### `board.your-turn` Your turn

- **Root:** `data-surface`
- **Reach:** the lane under Bot's turn
- **Holds:**
  - live sessions waiting on the owner, a Copilot lane held open by a question or a permission prompt among them
  - on a Copilot worker's row, its issue as the title, its state as a chip, one line on why it stopped, a Needs you line when something is asked of the owner, wrapped in full, and a merge request link when the lane has one
  - a needs folder trust chip on a session sitting on Copilot's trust prompt
  - the chief's row with a mailbox unread chip, only while the doorbell is on and a mailbox event has waited 15 minutes
  - the owner-check groups Before you start, Validate to close and Try what shipped, one fold each
  - an unfolded owner check's command block with Copy and its expected result, each missing one said on its own line
  - on an owner check with no note, a no note or note unconfirmed chip and, unfolded, why there is none
- **Does:**
  - a row unfolds its detail in place
  - Copy on an owner check's command block copies its lines, with this PC's fleet root in place of <root>
  - Trust this folder on a needs-folder-trust row answers Copilot's prompt with remember this folder
  - a group's Answer (n) opens the answer sheet, counting what the sheet will ask
  - the merge request link on a session row opens the merge request in a new tab
- **States:**
  - a row whose line could not be established reads no summary, never an older turn's words
  - answers being sent: a group with none left to ask shows a busy Sending (n), a row a busy Sending; neither takes a tap
  - answers not confirmed: the same buttons read Not confirmed and are disabled
- **Leads to:**
  - [Session drawer](#boarddrawer-session-drawer) (session row)
  - [Answer the chief](#boardanswer-sheet-answer-the-chief) (Answer)

### `board.drawer` Session drawer

- **Root:** none — the drawer is the open row's own list item, kept across the poll re-render, so it has no element of its own.
- **Reach:** a live session row in Bot's turn or Your turn
- **Holds:**
  - the last exchange between the user and the agent, with no user message when a hook's hold started it
  - the shared composer
  - the steer row, for a session other than the chief or a channel
  - Chat and Terminal
  - a kebab with Rename and Stop
- **Does:**
  - the chief's exchange poll and a live mic stop when the drawer closes
  - a row opened before the drawer's code has loaded shows its exchange being read, then the drawer
- **Leads to:**
  - [Drawer steer row](#boarddrawer-steer-drawer-steer-row) (the steer row)
  - [Drawer menu](#boarddrawer-menu-drawer-menu) (kebab)
  - [Session overlay](#terminaloverlay-session-overlay) (Terminal)
  - [Chat pane](#chatoverlay-chat-pane) (Chat)

### `board.drawer-steer` Drawer steer row

- **Root:** `data-surface`
- **Reach:** the row under the composer in a session drawer
- **Holds:**
  - Pause, or Continue once a Pause was sent
  - Refine
  - Restart, on a chief lane only
  - a line saying where a sent Pause stands
- **Does:**
  - Pause and Continue send a fixed steer the server words, and each tap sends once
  - the card reads pause sent until the lane's turn ends, then paused
  - a send that is unconfirmed or failed shows as its own state and is never resent
  - Refine points the composer at a note for the lane
  - Restart asks first, then quits the lane and resumes its conversation in a new session in the same folder
  - a detached session shows every button disabled with the reason
- **Leads to:** [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Restart)

### `board.drawer-menu` Drawer menu

- **Root:** `data-surface`
- **Reach:** the drawer's kebab
- **Holds:** Rename and Stop in the danger tone
- **Leads to:** [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) (Stop)

### `board.answer-sheet` Answer the chief

- **Root:** `data-surface`
- **Reach:**
  - Answer in an owner-check group or a chief question
  - the Answer button of the Overnight since 22:00 card
- **Holds:**
  - one block per waiting item with its options, the recommended one already picked
  - on chief questions with a recommendation, one button reading Clear all or Pick all recommended
  - an owner check's command block with Copy and its expected result
  - an Other field on every item
  - an Anything else box
  - Send answers, which reads Close once every answer is sent
  - a row per sent answer at the top, its state in words, a Retry on a failed one and a Dismiss on a not confirmed or failed one
- **Does:**
  - Send answers stores every answer at once and the sheet stays open on their rows, asking only what is unanswered
  - Close, once every answer is sent, closes the sheet; delivery stays tracked and a not confirmed answer stays on the Board
  - Retry on a failed row resends that answer alone, never a second time once it landed
  - Dismiss on a not confirmed or failed row drops it and sends nothing
  - Clear all empties the shown questions' picks, and an unpicked question is not sent; Pick all recommended puts them back; typed text and files stay
  - Copy on an owner check's command block copies its lines, with this PC's fleet root in place of <root>
  - tap a web address in a question or its detail opens it in a new tab
- **States:**
  - a sent answer is received, working, done, not confirmed or failed with its reason
  - a not confirmed message to the chief says to check the chief's Chat and turns done by itself once the chief's log shows it
  - the card locks only while Send answers stores the answers
- **Why:** one sheet answers everything that waits, instead of one dialog per question

### `board.mrs-jobs` MRs and jobs

- **Root:** `data-surface`
- **Reach:** the lane under Your turn, closed by default
- **Holds:**
  - first any supervised part that is not ok (the session host), then merge requests and pipeline jobs, one row each
  - a project whose default-branch pipeline is red, one row each with a CI failed chip that opens the failed pipeline on GitLab
- **Does:** a flagged session host's copy button copies the command that restarts it; the app never restarts it on its own
- **States:**
  - empty line; on the desktop grid a one-line strip whose sentence is cut when the window is narrow, whole on hover
  - a project whose pipelines could not be read, one row with a CI unknown chip

### `board.done` Done today

- **Root:** `data-surface`
- **Reach:** the last lane, closed by default
- **Holds:**
  - what finished today
  - on a row too narrow for both, the Merge request and Proof buttons sit under the title
  - a Playbook button on a row whose lane was started with a brief, until one is saved from it
  - under a row with a stored proof, the proof judge's verdict, the screenshot count and matrix, the gate result and the diff size
  - Show earlier, which adds one more day per tap up to a week
  - Merged overnight, Failed overnight and Jobs failed overnight groups at the foot, once the morning card's count opens them
- **Does:**
  - Playbook asks for a name and keeps the lane's brief as a playbook
  - Open proof shows the proof report; Looks fine remembers the owner's call on a judged doubt
  - a row whose doubts are answered, set aside with Looks fine or filed as a fix, leaves the card and stays gone after a reload
- **States:**
  - empty line
  - judge ok: a check mark and the judge's one sentence
  - doubt: each doubt quoted, with Open proof, Looks fine and File a fix
  - not judged: the reason the judge could not run or read the report, never shown as ok
- **Leads to:** [File a fix sheet](#boardproof-fix-sheet-file-a-fix-sheet) (File a fix)

### `board.proof-fix-sheet` File a fix sheet

- **Root:** `data-surface`
- **Reach:** File a fix on a Done row's judged doubt
- **Holds:**
  - the project it files in
  - the issue's title and body, pre-filled from the doubts, to edit
  - a File the issue button, the only way it files
- **Does:**
  - the body box grows to its text, as filled and as typed, so the sheet is the one thing that scrolls
  - files the issue labelled bug and assigned to the signed-in user, with a title of at most 72 characters, and tells the chief about it
  - a filing that fails leaves the doubt open and says why

## Settings

A group list in a pane; every row that holds more than a switch opens a sheet with a back arrow to the pane.

```mermaid
flowchart LR
  s7["Security group"]
  s8["Set password sheet"]
  s110["Settings page"]
  s111["Settings rows"]
  s112["Data structure group"]
  s113["Data structure sheet"]
  s114["Document sheet"]
  s115["GitHub Copilot sheet"]
  s116["Chief sheet"]
  s117["Chief model menu"]
  s118["GitLab sheet"]
  s119["Local hub sheet"]
  s120["Speech to text sheet"]
  s121["Serve over sheet"]
  s122["Launch preset menu"]
  s123["API tokens sheet"]
  s124["Folders sheet"]
  s125["Skill source menu"]
  s126["Chat folder menu"]
  s127["Passkeys sheet"]
  s128["Terminal sheet"]
  s129["Performance sheet"]
  s130["Diagnostics sheet"]
  s131["Update automatically row"]
  s132["Notifications group"]
  s1(["Tab header · Chrome"])
  s19(["Session menu · Code"])
  s20(["Stopped chief menu · Code"])
  s21(["Projects · Code"])
  s79(["Skills · Team OS"])
  s1 -->|"gear"| s110
  s7 -->|"Password"| s8
  s7 -->|"Passkeys"| s127
  s7 -->|"API tokens"| s123
  s19 -->|"Chief settings"| s116
  s20 -->|"Chief settings"| s116
  s21 -->|"Open Settings"| s124
  s79 -->|"Open Settings"| s124
  s110 -->|"the groups"| s111
  s110 -->|"a document row"| s114
  s110 -->|"the Data structure group"| s112
  s110 -->|"Coding agent"| s115
  s110 -->|"Chief"| s116
  s110 -->|"GitLab"| s118
  s110 -->|"Speed limits"| s129
  s110 -->|"Serve over"| s121
  s110 -->|"Speech to text"| s120
  s110 -->|"Local hub"| s119
  s110 -->|"Password"| s8
  s110 -->|"API tokens"| s123
  s110 -->|"Folders"| s124
  s110 -->|"Passkeys"| s127
  s110 -->|"Terminal"| s128
  s110 -->|"Diagnostics"| s130
  s112 -->|"a database row"| s113
  s115 -->|"preset kebab"| s122
  s116 -->|"model"| s117
  s116 -->|"Chief prompt"| s114
  s124 -->|"a source's kebab"| s125
  s124 -->|"a folder's kebab"| s126
```

### `shared.security` Security group

- **Root:** `data-surface`
- **Reach:** Security in Settings
- **Holds:**
  - the Password row, reading Set, Not set (attention tone) or Unknown when it could not be read
  - the Passkeys and API tokens rows
- **Why:** the fleet's vendored Security group
- **Leads to:**
  - [Set password sheet](#sharedset-password-set-password-sheet) (Password)
  - [Passkeys sheet](#settingspasskeys-passkeys-sheet) (Passkeys)
  - [API tokens sheet](#settingstokens-api-tokens-sheet) (API tokens)

### `shared.set-password` Set password sheet

- **Root:** `data-surface`
- **Reach:** Password in Security
- **Holds:** New password and Confirm fields, one error line and Save
- **Does:** Save stores the new password; every later sign-in uses it
- **States:** the two entries differ, saving, saved (Done), saved and waiting for a restart (Restart now, Later)
- **Why:** the fleet's vendored security-settings; this app never needs the restart

### `settings.pane` Settings page

- **Root:** `data-surface`
- **Reach:** the gear in any tab header
- **Holds:**
  - Header: the title and Close; under it the build
  - Documents, Data structure, Appearance, Agents, Sessions, Photo compression, Board, Performance, Notifications, Connections, Security, This PC and Updates groups
- **Does:**
  - a row that shows a value opens its sheet; a switch saves when you tap anywhere on its row
  - Close or Escape returns to the tab underneath
- **States:** the Documents group is hidden until the server lists documents; each section is its own group labelled Documents and its name (Start here, This app, Chief, Fleet, Other), with the Chief section folded and showing its count; an unreadable list shows Couldn't read the documents list with Retry
- **Leads to:**
  - [Settings rows](#settingsgroups-settings-rows) (the groups)
  - [Document sheet](#settingsdocument-document-sheet) (a document row)
  - [Data structure group](#settingsdata-structure-data-structure-group) (the Data structure group)
  - [GitHub Copilot sheet](#settingscopilot-github-copilot-sheet) (Coding agent)
  - [Chief sheet](#settingschief-chief-sheet) (Chief)
  - [GitLab sheet](#settingsgitlab-gitlab-sheet) (GitLab)
  - [Performance sheet](#settingsperformance-performance-sheet) (Speed limits)
  - [Serve over sheet](#settingsserving-serve-over-sheet) (Serve over)
  - [Speech to text sheet](#settingsspeech-speech-to-text-sheet) (Speech to text)
  - [Local hub sheet](#settingshub-local-hub-sheet) (Local hub)
  - [Set password sheet](#sharedset-password-set-password-sheet) (Password)
  - [API tokens sheet](#settingstokens-api-tokens-sheet) (API tokens)
  - [Folders sheet](#settingsfolders-folders-sheet) (Folders)
  - [Passkeys sheet](#settingspasskeys-passkeys-sheet) (Passkeys)
  - [Terminal sheet](#settingsterminal-terminal-sheet) (Terminal)
  - [Diagnostics sheet](#settingsdiagnostics-diagnostics-sheet) (Diagnostics)

### `settings.groups` Settings rows

- **Root:** none — rows inside the Settings page, which has one root for all of them.
- **Reach:** the Settings page
- **Holds:**
  - Appearance - a Text size choice of Small, Default and Large; a Full screen on Edge switch with a hint line, shown only in Edge; an Install as app row that says whether this browser can install Lite and why not
  - Sessions - the Open in a new window switch, Window browser (Chrome, Edge, Default) and the Open in Chat switch, with a help line that explains all three
  - Photo compression - Photos (Off, Light, Standard), with a help line on what each level uploads
  - This PC - the switches Start at log on, Awake with lid closed and Prevent lock, each with a help line
- **Does:**
  - a switch saves when tapped and shows ON or OFF
  - Full screen on Edge hides the address bar and toolbar, is remembered on this device, and comes back on the first tap after a reload; the switch is the one way to turn it off
- **States:**
  - Full screen on Edge is absent in any browser that is not Edge or has no full screen for web pages
  - Full screen on Edge, on but out of full screen after a reload or the back gesture, adds a Tap anywhere to go full screen line
  - Install as app shows Installed, Ready, Blocked, Not offered or Unavailable, with a sentence under the group
  - Awake with lid closed is hidden on a machine that cannot set it, and shows its own status line

### `settings.data-structure` Data structure group

- **Root:** `data-surface`
- **Reach:** Settings › Data structure
- **Holds:** one row per Lite database: how many tables it has, or Unknown
- **Does:**
  - a tap opens that database's sheet
  - the files are read each time Settings opens, never on a poll
- **States:**
  - Checking… while an answer is awaited, when the row opens nothing
  - Unknown when the database could not be read; never an empty one
- **Leads to:** [Data structure sheet](#settingsdata-structure-sheet-data-structure-sheet) (a database row)

### `settings.data-structure-sheet` Data structure sheet

- **Root:** `data-surface`
- **Reach:** Settings › Data structure › a database
- **Holds:**
  - the tables as a list or a diagram of their links
  - one table with its neighbours, columns, links and indexes
  - Copy Mermaid, and Try again when the database could not be read
- **Does:**
  - a tap on a table opens it with the tables it links to; the back arrow returns to all tables
  - structure only, never a row of data
- **States:**
  - a declared link is solid; one inferred from a column name is dashed and says so
  - a database that could not be read says why

### `settings.document` Document sheet

- **Root:** `data-surface`
- **Reach:**
  - a row in the Documents group
  - Chief prompt in the Chief sheet
- **Holds:**
  - when the file last changed, and its repo
  - the document's text, a leading frontmatter block listed as YAML
  - Copy Markdown and Open on GitHub
  - Retry when the read failed
  - Done
- **Does:**
  - a link to another listed document opens it in this sheet; any other relative link shows its label as plain text
  - Back returns to the document the link was followed from, at the same place, then to where the sheet was opened

### `settings.copilot` GitHub Copilot sheet

- **Root:** `data-surface`
- **Reach:** Coding agent in Agents
- **Holds:**
  - Model, Effort and Context choices
  - switches for Autopilot, Skip permission prompts and Remote session, with a line saying whether Copilot's own setting is on now
  - the sign-in instruction
  - Models offered, one id per line
  - a line with an Add button when the saved list lacks a default model
  - Usage card, the fallback monthly allowance in AI credits the Code tab's Usage card names when the plan's own allowance cannot be read, with a line naming its source and scope
  - Launch presets, the saved list with a kebab on each row and one form (name, model from the list above, effort the model offers, context tier) that adds a preset or, from Edit, changes one
  - Done
- **Does:**
  - Effort applies only with a model picked here
  - Add appends the missing default models to the saved list
  - a preset is saved as it is added, edited, renamed on its row or removed, and then appears in the Coding launch dropdown; a refusal shows under the field it is about
  - Remote session is applied at each Copilot launch from Coding, Team OS and the Board; off starts sessions unshared
- **Why:** Copilot takes its model at launch from here and has no in-session switch the launcher drives
- **Leads to:** [Launch preset menu](#settingspreset-menu-launch-preset-menu) (preset kebab)

### `settings.chief` Chief sheet

- **Root:** `data-surface`
- **Reach:**
  - Chief in Agents
  - Chief settings in a chief menu
- **Holds:**
  - the chief's model, context and effort, and a worker cap, 0 to 10 (0: the chief starts no lanes on its own)
  - a line naming a saved chief model the Copilot list no longer offers
  - a switch for counting only chief-dispatched sessions
  - a Skills folder field, with a line saying whether each issue skill is found, missing or unknown
  - Automations - Doorbell, Fallback check in minutes, Auto-drain queue, Autopilot (Off, Dry run or On), Auto-compact with its threshold and Job failures
  - Queue triggers, each off by default - Label (with its label name), Red CI and Schedule (with its entries, one per line: daily or a weekday, a time, the issue, an optional brief)
  - Timings - Doorbell re-ring in seconds, Unread mail alert, Re-offer claimed mail and Turn-end hold in minutes
  - How the chief works, read-only - the loop strip (Lane ends, Doorbell, Inbox, Verify, Stop and plan, Drain next)
  - Right now - the live worker cap, doorbell, fallback ring and compact values, each a button to its setting
  - Asks you when and Never does
  - Fixed values and rules - the fixed timings, each with its value and reason, and the fixed rules
  - a Chief prompt row with Open
  - a one-line explanation under every control
  - Done
- **Does:**
  - each switch saves when tapped and no restart is needed
  - Fallback check saves on change; 0 turns it off
  - Autopilot saves on change; On closes out finished lanes without the chief, Dry run only writes what it would do to the journal
  - the trigger label and schedule entries save on change; a schedule line that cannot be read is refused and named
  - each Timings field saves on change within its range and applies without a restart
  - model, context and effort apply when the chief next starts; Same as Coding agent follows that sheet
  - a chief model outside the Copilot list starts on Copilot's own pick, with a warning
  - the Skills folder saves on blur; empty uses the bundled issue skills, and a lane start is refused while one is missing
  - tapping a loop step shows one sentence about it, and tapping it again hides it
  - tapping a Right now value scrolls to its setting and focuses it
  - a saved setting updates Right now without a reload
- **States:** a Right now value whose settings file cannot be read says unknown, never a default
- **Leads to:**
  - [Chief model menu](#settingschief-model-menu-chief-model-menu) (model)
  - [Document sheet](#settingsdocument-document-sheet) (Chief prompt)

### `settings.chief-model-menu` Chief model menu

- **Root:** `data-surface`
- **Reach:** the Model picker in the Chief sheet
- **Holds:** Default and every model Settings offers

### `settings.gitlab` GitLab sheet

- **Root:** `data-surface`
- **Reach:** GitLab in Board
- **Holds:**
  - the GitLab group and the GitLab host, blank meaning gitlab.com
  - help saying a personal (user) namespace does not work as the group
  - Token location, a glab config folder or config.yml or a token file, blank meaning glab's own sign-in then .env
  - Test GitLab connection, with its result line
  - Done
- **Does:**
  - the fields save as they change (on leaving the field or Enter); only the token's path is saved
  - Test GitLab connection reports one state and the sign-in used, never the token

### `settings.hub` Local hub sheet

- **Root:** `data-surface`
- **Reach:** Local hub in Connections
- **Holds:**
  - the hub address, blank meaning it is looked up (the FLEET_LOCAL_LLM_HUB_LITE_URL variable, then ~/.fleet/endpoints.toml, then detection on this PC)
  - a line naming the address in use and its source (saved, variable, machine file or detected), or why none is known
  - Use the local hub, which saves the address detected on this PC and saves nothing when none is
  - Done, and a result line
- **Does:**
  - the address saves as it changes (on leaving the field or Enter)
  - a non-blank address is saved only when the hub answers /healthz now; a bad address or a hub that does not answer is refused with the reason, the saved value stays and the field goes back to it
  - saving a blank address goes back to the lookup; either change takes effect without a restart
  - the PC load sheet's Health row reads Not confirmed, with the reason, while no hub is saved or found or the hub does not answer
- **States:** the Settings row reads This PC for a saved loopback address or the saved host and port; unsaved, Variable, Machine file or Detected with the port or host; else Not found

### `settings.speech` Speech to text sheet

- **Root:** `data-surface`
- **Reach:** Speech to text in Connections
- **Holds:**
  - a Dictation switch, the Base URL (blank uses the local hub), an optional Model and an optional API key that is never shown again
  - with the Base URL blank, a line naming where audio goes, or why nowhere
  - Remove key, once a key is set
  - Test connection, with its result line
  - Keep recordings (hours), 0 keeping none
  - Recent recordings, newest first, with Refresh; each take shows its time, length and status, with Play and Transcribe, a transcript with Copy once transcribed, and the browser's own reason beside the error of a take it could not convert
  - Done
- **Does:**
  - every field saves as it changes
  - Test connection sends a short test recording with the saved settings and reports Transcribes, Refuses audio, Reachable (transcription not confirmed), Refused or Unknown, with a reason
  - with Dictation off no record button shows in any message box
  - with a local hub as the Base URL a take's text appears in the box while it is recorded; any other endpoint gets the text once the take stops
  - the recordings list loads each time the sheet opens; Play fetches the kept audio, Transcribe converts it to 16 kHz mono WAV in the browser and sends that to the saved endpoint (the stored recording goes as it is only where the browser cannot convert, and the server then needs ffmpeg)
- **States:**
  - the Settings row reads Off, On or No URL
  - a take reads Recording, Transcribed, Failed (with the reason, and why its browser could not convert it when that was recorded), Not transcribed or Incomplete (its page closed mid-take)
  - with nothing kept the list reads No recordings kept; a list that could not be read says so

### `settings.serving` Serve over sheet

- **Root:** `data-surface`
- **Reach:** Serve over in Connections
- **Holds:**
  - Automatic, HTTPS, HTTP and Both, one of them pressed
  - a line saying whether this page is on a secure address
  - HTTP port, shown only for Both
  - a line, shown only when the last start could not bind that port, saying plain HTTP is off and HTTPS is still served
  - the certificate on this PC, with Create certificate when there is none
  - help on what a self-signed certificate still blocks and the no-install routes to a trusted one
  - Done
- **Does:**
  - a mode or port saves at once and applies when the app restarts
  - Create certificate writes a self-signed pair for this PC's names into webapp/certificates/ and never replaces one
- **States:**
  - the Settings row reads Automatic, HTTPS, HTTP or Both, and Both adds the HTTP port
  - the certificate line reads No certificate, a self-signed certificate or a certificate, with its expiry date

### `settings.preset-menu` Launch preset menu

- **Root:** `data-surface`
- **Reach:** the kebab on a saved launch preset in the GitHub Copilot sheet
- **Holds:**
  - Edit
  - Remove

### `settings.tokens` API tokens sheet

- **Root:** `data-surface`
- **Reach:** API tokens in Security
- **Holds:**
  - the tokens that each run one job from a link
  - a label, a job and Create token, with the value shown once beside Copy
  - Done
- **States:** empty - No tokens yet, with Create a token

### `settings.folders` Folders sheet

- **Root:** `data-surface`
- **Reach:**
  - Folders in This PC
  - an empty state's Open Settings
- **Holds:**
  - Projects folder, Hidden projects, Apps folder, Team OS folder, Copilot folder and Privacy term list
  - Skill sources with one row per source showing its skills folder and working folder, and a form to add one or edit the row being edited
  - Chat file folders with an Add action and one row per folder
  - Done
- **States:** a refused source names the field it is about, a missing folder or a repeated name, beside that field
- **Leads to:**
  - [Skill source menu](#settingsskill-source-menu-skill-source-menu) (a source's kebab)
  - [Chat folder menu](#settingsoutbox-menu-chat-folder-menu) (a folder's kebab)

### `settings.skill-source-menu` Skill source menu

- **Root:** `data-surface`
- **Reach:** a skill source's kebab in the Folders sheet
- **Holds:** Edit, which loads the source into the form, and Remove, which is off for the source made from the Team OS folder

### `settings.outbox-menu` Chat folder menu

- **Root:** `data-surface`
- **Reach:** a Chat file folder's kebab
- **Holds:** Remove

### `settings.passkeys` Passkeys sheet

- **Root:** `data-surface`
- **Reach:** Passkeys in Security
- **Holds:**
  - the enrollment status
  - Enroll this device
  - Done
- **States:** enrolling is only offered while the tray's enrollment window is open

### `settings.terminal` Terminal sheet

- **Root:** `data-surface`
- **Reach:** Terminal in This PC
- **Holds:**
  - Terminal history in lines and the Large file limit in MB
  - the switches Allow private network without Tailscale and Also allow screen view without Tailscale, each with a help line
  - Done
- **Does:**
  - turning either switch on asks first, with a warning that names what it opens; turning it off saves at once
  - a switch saves through the passkey unlock and works only on the PC itself or over Tailscale
- **States:** the screen switch is off and dimmed while the private-network switch is off, and turns off with it

### `settings.performance` Performance sheet

- **Root:** `data-surface`
- **Reach:** Speed limits in Performance
- **Holds:**
  - a Machine preset choice of Standard, Light machine and Custom, with a help line
  - a read-only health line with CPU, free memory, requests in flight, agent processes and lanes against the worker cap
  - a field for each speed limit, each with its default and range in a help line - the Board, session list and open chat refresh in seconds, a switch to pause while the tab is hidden, the thread pools for session and Board reads, transcript reads, sends, other requests and git status, the git status cache, the transcript page cache, the transcript tail cache, the missing-log wait and the request budget scale
  - a Dictation group with a Live dictation streaming switch, on in Standard and off in Light machine
  - Done
- **Does:**
  - each field saves when it is left and a value the server refuses stays in the field with the reason under it
  - choosing a preset saves every limit at once; nothing needs a restart
- **States:**
  - Custom is dimmed until the values match neither preset; choosing it does nothing, since it names a state
  - a health figure that could not be read says unknown with the reason, never zero

### `settings.diagnostics` Diagnostics sheet

- **Root:** `data-surface`
- **Reach:** Diagnostics in This PC
- **Holds:**
  - a Window choice of Last 15 minutes, Last hour and Last 3 hours, with a help line naming what is collected and that secrets are removed
  - Save diagnostics
- **Does:**
  - Save diagnostics writes one redacted text file of every Lite log in the window on the PC and shows its record count, size and path
  - Download the file appears once a file is saved and hands it to the browser
  - both go through the passkey unlock

### `settings.auto-update` Update automatically row

- **Root:** `data-surface`
- **Reach:** Settings › Updates
- **Holds:** a switch, Update automatically, off by default
- **Does:**
  - on, the app pulls a checkout that is only behind each time it starts, then offers Restart; it never restarts by itself
  - the switch shows what the app kept, and saving takes the passkey or the PC itself
- **States:**
  - hidden until the app answers the setting
  - a refused or failed save leaves the switch where it was and says why

### `settings.notifications` Notifications group

- **Root:** `data-surface`
- **Reach:** Settings › Notifications
- **Holds:**
  - a This device switch that subscribes this device to Board notifications
  - once subscribed, a switch each for Chief questions, Your session needs you and Job or pipeline failed (on by default) and Lane merged (off by default)
  - a Quiet hours switch named with its window, on by default from 23:00 to 06:30
  - while quiet hours are on, an Urgent switch per kind (off by default) that lets that kind be delivered at once during the window
  - a status line and a footnote
- **Does:**
  - This device asks the browser for permission, subscribes and saves the device; off unsubscribes it
  - each kind switch, the quiet switch and each urgent switch save at once for this device, and the server honours them
  - a notification tap opens the matching Board card (a session's card, the Chief's plan card, or the MRs and Jobs lane)
  - saving takes the passkey; with none at hand the first tap unlocks and shows the saved switches
- **States:**
  - a device that cannot receive push (no HTTPS, an iPhone outside the Home Screen app, a browser without push, notifications blocked) shows only the reason, never a switch
  - a browser that refuses the notification worker or the subscription (a self-signed certificate it will not trust for notifications) shows the browser's own reason under the group after This device is tapped
  - a worktree or test copy of the launcher shows that it sends no notifications, never a switch
  - Unknown on the kind, quiet and urgent switches until the saved switches are read
  - read when Settings opens, never polled

## Keys and gestures

Inputs that are not elements.

```mermaid
flowchart LR
  s133["Swipe a row"]
  s134["Long-press hint"]
  s135["Screen view keys"]
  s136["Composer keys"]
  s51(["Screen view · Screen"])
  s41(["On-screen keys · Terminal"])
  s135 -->|"Screen view"| s51
  s136 -->|"keys button"| s41
```

### `keys.swipe-row` Swipe a row

- **Root:** none — a touch gesture on a list row, with no element of its own.
- **Reach:** a horizontal drag on a row that declares swipe actions, on touch or a pen
- **Does:**
  - a partial swipe rests open on the action and a tap commits it; a full swipe or a fast flick commits as released
  - a mouse never swipes, so the row's kebab is the route on a desktop
  - a drag that starts in the leftmost 24px is left to the system back gesture
- **Why:** the kebab is the single-pointer alternative a path gesture needs

### `keys.long-press-hint` Long-press hint

- **Root:** none — a hold on an icon-only control, which toasts its title.
- **Reach:** holding the context ring, the Terminal and Chat toggle or the keys button for half a second
- **Does:**
  - the toast says what the control does, since a touch screen has no hover
  - the hold never triggers the control

### `keys.screen` Screen view keys

- **Root:** none — key and pointer paths into the Screen view, with no element of their own.
- **Reach:** a hardware keyboard, the phone keyboard raised by the keyboard button, a three-finger tap
- **Does:**
  - a hardware key goes to the PC, combined with the keys bar's sticky modifiers
  - the keyboard button and a three-finger tap raise and lower the phone keyboard
  - the keys bar follows the visual viewport while the phone keyboard is up
- **Leads to:** [Screen view](#screenview-screen-view) (Screen view)

### `keys.composer` Composer keys

- **Root:** none — key paths in the shared composer, with no element of their own.
- **Reach:** the composer in the terminal, Chat, the Board drawer and the answer sheet
- **Does:**
  - Send forwards the text over the PTY socket, then a submitting Enter as a separate frame
  - a paste of an image or files queues an upload
- **Leads to:** [On-screen keys](#terminalkeys-popover-on-screen-keys) (keys button)

## Link index

| From | Via | To |
|---|---|---|
| [Primary navigation](#chromenav-primary-navigation) | Board | [Board tab](#boardtab-board-tab) |
| [Primary navigation](#chromenav-primary-navigation) | Code | [Code tab](#codetab-code-tab) |
| [Primary navigation](#chromenav-primary-navigation) | Team | [Team OS tab](#teamtab-team-os-tab) |
| [Primary navigation](#chromenav-primary-navigation) | Apps | [Apps tab](#appstab-apps-tab) |
| [Primary navigation](#chromenav-primary-navigation) | Jobs | [Jobs tab](#jobstab-jobs-tab) |
| [Tab header](#chromehome-head-tab-header) | CPU reading | [PC load sheet](#chromecpu-sheet-pc-load-sheet) |
| [Tab header](#chromehome-head-tab-header) | gear | [Settings page](#settingspane-settings-page) |
| [PC load sheet](#chromecpu-sheet-pc-load-sheet) | Screen View live | [Screen view](#screenview-screen-view) |
| [Security group](#sharedsecurity-security-group) | Password | [Set password sheet](#sharedset-password-set-password-sheet) |
| [Security group](#sharedsecurity-security-group) | Passkeys | [Passkeys sheet](#settingspasskeys-passkeys-sheet) |
| [Security group](#sharedsecurity-security-group) | API tokens | [API tokens sheet](#settingstokens-api-tokens-sheet) |
| [Code tab](#codetab-code-tab) | Usage | [Usage](#codeusage-usage) |
| [Code tab](#codetab-code-tab) | Sessions | [Sessions](#codesessions-sessions) |
| [Code tab](#codetab-code-tab) | Projects | [Projects](#codeprojects-projects) |
| [Code tab](#codetab-code-tab) | header | [Tab header](#chromehome-head-tab-header) |
| [Usage](#codeusage-usage) | card tap or kebab | [Usage menu](#codeusage-menu-usage-menu) |
| [Usage menu](#codeusage-menu-usage-menu) | Usage details | [Usage details sheet](#codeusage-sheet-usage-details-sheet) |
| [Usage menu](#codeusage-menu-usage-menu) | History | [History sheet](#codehistory-sheet-history-sheet) |
| [Sessions](#codesessions-sessions) | row tap | [Session overlay](#terminaloverlay-session-overlay) |
| [Sessions](#codesessions-sessions) | row kebab | [Session menu](#codesession-menu-session-menu) |
| [Sessions](#codesessions-sessions) | stopped chief kebab | [Stopped chief menu](#codechief-menu-stopped-chief-menu) |
| [Session menu](#codesession-menu-session-menu) | Links | [Links sheet](#terminallinks-sheet-links-sheet) |
| [Session menu](#codesession-menu-session-menu) | Rename | [Rename session](#terminalrename-dialog-rename-session) |
| [Session menu](#codesession-menu-session-menu) | Stop and Restart | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Session menu](#codesession-menu-session-menu) | Chief settings | [Chief sheet](#settingschief-chief-sheet) |
| [Stopped chief menu](#codechief-menu-stopped-chief-menu) | Chief settings | [Chief sheet](#settingschief-chief-sheet) |
| [Projects](#codeprojects-projects) | row kebab | [Project menu](#codeproject-menu-project-menu) |
| [Projects](#codeprojects-projects) | preset dropdown | [Launch preset menu](#codepreset-menu-launch-preset-menu) |
| [Projects](#codeprojects-projects) | Sync all | [Sync all sheet](#codegit-sync-sheet-sync-all-sheet) |
| [Projects](#codeprojects-projects) | Open Settings | [Folders sheet](#settingsfolders-folders-sheet) |
| [Projects](#codeprojects-projects) | row tap | [Session overlay](#terminaloverlay-session-overlay) |
| [Project menu](#codeproject-menu-project-menu) | Show changes | [Changes overlay](#codechanges-overlay-changes-overlay) |
| [Team mirrors](#codeteam-mirror-team-mirrors) | an unlinked row, or a linked row's kebab | [Link team repo sheet](#codeteam-mirror-link-link-team-repo-sheet) |
| [Team mirrors](#codeteam-mirror-team-mirrors) | a linked row | [Publish sheet](#codeteam-mirror-preview-publish-sheet) |
| [Team mirrors](#codeteam-mirror-team-mirrors) | Publish all | [Publish all sheet](#codeteam-mirror-publish-all-publish-all-sheet) |
| [Changes overlay](#codechanges-overlay-changes-overlay) | file kebab | [Changed file menu](#codechanges-file-menu-changed-file-menu) |
| [Changes overlay](#codechanges-overlay-changes-overlay) | project file row kebab | [Project changed file menu](#codechanges-row-menu-project-changed-file-menu) |
| [Changes overlay](#codechanges-overlay-changes-overlay) | bar kebab | [Changed files bar menu](#codechanges-bar-menu-changed-files-bar-menu) |
| [Project changed file menu](#codechanges-row-menu-project-changed-file-menu) | Discard changes or Delete file | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Changed files bar menu](#codechanges-bar-menu-changed-files-bar-menu) | a Discard all choice | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Session overlay](#terminaloverlay-session-overlay) | Terminal mode | [Terminal](#terminalhost-terminal) |
| [Session overlay](#terminaloverlay-session-overlay) | model chip | [Switch model sheet](#terminalmodel-sheet-switch-model-sheet) |
| [Session overlay](#terminaloverlay-session-overlay) | context ring | [Session usage sheet](#terminalcontext-sheet-session-usage-sheet) |
| [Session overlay](#terminaloverlay-session-overlay) | Chat mode | [Chat pane](#chatoverlay-chat-pane) |
| [Session overlay](#terminaloverlay-session-overlay) | bar kebab | [Overlay session menu](#terminalsession-menu-overlay-session-menu) |
| [Terminal](#terminalhost-terminal) | keys button | [On-screen keys](#terminalkeys-popover-on-screen-keys) |
| [Terminal](#terminalhost-terminal) | attach button | [Attach menu](#terminalattach-menu-attach-menu) |
| [Overlay session menu](#terminalsession-menu-overlay-session-menu) | Download snapshot (Save file) | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Overlay session menu](#terminalsession-menu-overlay-session-menu) | Rename | [Rename session](#terminalrename-dialog-rename-session) |
| [Overlay session menu](#terminalsession-menu-overlay-session-menu) | Links | [Links sheet](#terminallinks-sheet-links-sheet) |
| [Overlay session menu](#terminalsession-menu-overlay-session-menu) | Changed files | [Changes overlay](#codechanges-overlay-changes-overlay) |
| [Overlay session menu](#terminalsession-menu-overlay-session-menu) | Stop and kill | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Chat pane](#chatoverlay-chat-pane) | queued chip | [Queued messages](#chatqueued-sheet-queued-messages) |
| [Chat pane](#chatoverlay-chat-pane) | image thumbnail | [Image lightbox](#chatlightbox-image-lightbox) |
| [Chat pane](#chatoverlay-chat-pane) | tap a file chip | [File chip menu](#chatfile-menu-file-chip-menu) |
| [Chat pane](#chatoverlay-chat-pane) | tap a folder chip | [Folder view](#chatfolder-view-folder-view) |
| [Chat pane](#chatoverlay-chat-pane) | HTML document card | [HTML viewer](#chathtml-viewer-html-viewer) |
| [Chat pane](#chatoverlay-chat-pane) | a finished turn | [Turn cards and step lines](#chatturn-cards-turn-cards-and-step-lines) |
| [Chat pane](#chatoverlay-chat-pane) | an agent question | [Agent question card](#chatquestion-card-agent-question-card) |
| [Turn cards and step lines](#chatturn-cards-turn-cards-and-step-lines) | file row | [Changes overlay](#codechanges-overlay-changes-overlay) |
| [Turn cards and step lines](#chatturn-cards-turn-cards-and-step-lines) | tap a file chip | [File chip menu](#chatfile-menu-file-chip-menu) |
| [File chip menu](#chatfile-menu-file-chip-menu) | Open an image | [Image lightbox](#chatlightbox-image-lightbox) |
| [File chip menu](#chatfile-menu-file-chip-menu) | Open a text, Markdown or HTML file | [HTML viewer](#chathtml-viewer-html-viewer) |
| [File chip menu](#chatfile-menu-file-chip-menu) | Show changes | [Changes overlay](#codechanges-overlay-changes-overlay) |
| [Folder view](#chatfolder-view-folder-view) | Open a file or image | [HTML viewer](#chathtml-viewer-html-viewer) |
| [Screen view](#screenview-screen-view) | Quality | [Quality sheet](#screenquality-sheet-quality-sheet) |
| [Screen view](#screenview-screen-view) | Paste to PC | [Paste to PC sheet](#screenpaste-sheet-paste-to-pc-sheet) |
| [Screen view](#screenview-screen-view) | readout switch | [Readout](#screenreadout-readout) |
| [Apps tab](#appstab-apps-tab) | Running | [Running](#appsrunning-running) |
| [Apps tab](#appstab-apps-tab) | Other ports | [Other ports card](#appsother-ports-card-other-ports-card) |
| [Apps tab](#appstab-apps-tab) | Apps | [Apps list](#appsapps-apps-list) |
| [Apps tab](#appstab-apps-tab) | Trays | [Trays](#appstrays-trays) |
| [Apps tab](#appstab-apps-tab) | Mini apps | [Mini apps](#appsmini-apps-mini-apps) |
| [Running](#appsrunning-running) | row kebab | [Running app menu](#appsrunning-menu-running-app-menu) |
| [Running](#appsrunning-running) | Other ports | [Other ports sheet](#appsother-ports-sheet-other-ports-sheet) |
| [Running app menu](#appsrunning-menu-running-app-menu) | Stop | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Other ports card](#appsother-ports-card-other-ports-card) | row kebab | [Listener menu](#appslistener-menu-listener-menu) |
| [Other ports sheet](#appsother-ports-sheet-other-ports-sheet) | row kebab | [Listener menu](#appslistener-menu-listener-menu) |
| [Listener menu](#appslistener-menu-listener-menu) | Stop process | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Apps list](#appsapps-apps-list) | row kebab | [App menu](#appsapp-menu-app-menu) |
| [Apps list](#appsapps-apps-list) | Scan for new apps | [New entries sheet](#appsscan-sheet-new-entries-sheet) |
| [App menu](#appsapp-menu-app-menu) | Rename | [Rename](#appsrename-dialog-rename) |
| [Jobs tab](#jobstab-jobs-tab) | Next up | [Next up](#jobsnext-up-next-up) |
| [Jobs tab](#jobstab-jobs-tab) | Jobs | [Jobs list](#jobslist-jobs-list) |
| [Jobs tab](#jobstab-jobs-tab) | wide layout | [This week](#jobsweek-this-week) |
| [Next up](#jobsnext-up-next-up) | Next up title | [Schedule sheet](#jobsagenda-sheet-schedule-sheet) |
| [Jobs list](#jobslist-jobs-list) | filters | [Sort and filter](#jobssort-sheet-sort-and-filter) |
| [Jobs list](#jobslist-jobs-list) | Add job | [Add or edit job](#jobsjob-dialog-add-or-edit-job) |
| [Jobs list](#jobslist-jobs-list) | row tap | [Job sheet](#jobsjob-sheet-job-sheet) |
| [Jobs list](#jobslist-jobs-list) | row kebab | [Job menu](#jobsjob-menu-job-menu) |
| [Job menu](#jobsjob-menu-job-menu) | Run now | [Run job](#jobsrun-dialog-run-job) |
| [Job menu](#jobsjob-menu-job-menu) | Edit | [Add or edit job](#jobsjob-dialog-add-or-edit-job) |
| [Job menu](#jobsjob-menu-job-menu) | Remove | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Job sheet](#jobsjob-sheet-job-sheet) | Run now | [Run job](#jobsrun-dialog-run-job) |
| [Team OS tab](#teamtab-team-os-tab) | Running | [Running skill sessions](#teamrunning-running-skill-sessions) |
| [Team OS tab](#teamtab-team-os-tab) | Skills | [Skills](#teamskills-skills) |
| [Team OS tab](#teamtab-team-os-tab) | Weekly recap | [Weekly recap](#teamrecap-weekly-recap) |
| [Running skill sessions](#teamrunning-running-skill-sessions) | a session row | [Session overlay](#terminaloverlay-session-overlay) |
| [Skills](#teamskills-skills) | model picker | [Skill model menu](#teammodel-menu-skill-model-menu) |
| [Skills](#teamskills-skills) | row kebab | [Skill menu](#teamskill-menu-skill-menu) |
| [Skills](#teamskills-skills) | Open Settings | [Folders sheet](#settingsfolders-folders-sheet) |
| [Skill menu](#teamskill-menu-skill-menu) | History | [Conversation history](#teamhistory-sheet-conversation-history) |
| [Skill menu](#teamskill-menu-skill-menu) | Read | [Skill sheet](#teamskill-sheet-skill-sheet) |
| [Skill menu](#teamskill-menu-skill-menu) | Start with arguments, a one-line field sent after the skill's command and refused when it holds a line break, more than 300 characters or a shell symbol | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Skill sheet](#teamskill-sheet-skill-sheet) | a file | [Skill file](#teamdoc-sheet-skill-file) |
| [Conversation history](#teamhistory-sheet-conversation-history) | a row's kebab | [Conversation menu](#teamhistory-menu-conversation-menu) |
| [Conversation history](#teamhistory-sheet-conversation-history) | a row's tap, or Read | [Skill file](#teamdoc-sheet-skill-file) |
| [Conversation menu](#teamhistory-menu-conversation-menu) | Read | [Skill file](#teamdoc-sheet-skill-file) |
| [Conversation menu](#teamhistory-menu-conversation-menu) | Rename, a name field that keeps the date | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Skill file](#teamdoc-sheet-skill-file) | Delete log | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Board tab](#boardtab-board-tab) | the morning card | [Overnight since 22:00](#boarddigest-overnight-since-2200) |
| [Board tab](#boardtab-board-tab) | project combo | [Project combo list](#boardrepo-menu-project-combo-list) |
| [Board tab](#boardtab-board-tab) | Backlog | [Backlog](#boardbacklog-backlog) |
| [Board tab](#boardtab-board-tab) | Since you last looked | [Since you last looked](#boardjournal-since-you-last-looked) |
| [Board tab](#boardtab-board-tab) | Chief's plan | [Chief's plan](#boardchief-plan-chiefs-plan) |
| [Board tab](#boardtab-board-tab) | Bot's turn | [Bot's turn](#boardbots-turn-bots-turn) |
| [Board tab](#boardtab-board-tab) | Playbooks | [Playbooks card](#boardplaybooks-playbooks-card) |
| [Board tab](#boardtab-board-tab) | Leftover worktrees | [Leftover worktrees card](#boardworktrees-leftover-worktrees-card) |
| [Board tab](#boardtab-board-tab) | Your turn | [Your turn](#boardyour-turn-your-turn) |
| [Board tab](#boardtab-board-tab) | MRs and jobs | [MRs and jobs](#boardmrs-jobs-mrs-and-jobs) |
| [Board tab](#boardtab-board-tab) | Done today | [Done today](#boarddone-done-today) |
| [Backlog](#boardbacklog-backlog) | Start with | [Start with menu](#boardmodel-menu-start-with-menu) |
| [Backlog](#boardbacklog-backlog) | row kebab | [Issue menu](#boardissue-menu-issue-menu) |
| [Issue menu](#boardissue-menu-issue-menu) | Start with playbook | [Start with a playbook sheet](#boardplaybook-start-start-with-a-playbook-sheet) |
| [Overnight since 22:00](#boarddigest-overnight-since-2200) | Answer | [Answer the chief](#boardanswer-sheet-answer-the-chief) |
| [Overnight since 22:00](#boarddigest-overnight-since-2200) | merged, failed or jobs failed | [Done today](#boarddone-done-today) |
| [Overnight since 22:00](#boarddigest-overnight-since-2200) | pipelines red | [MRs and jobs](#boardmrs-jobs-mrs-and-jobs) |
| [Overnight since 22:00](#boarddigest-overnight-since-2200) | sessions running | [Bot's turn](#boardbots-turn-bots-turn) |
| [Chief's plan](#boardchief-plan-chiefs-plan) | a row's note | [Plan note](#boardplan-note-sheet-plan-note) |
| [Chief's plan](#boardchief-plan-chiefs-plan) | questions | [Answer the chief](#boardanswer-sheet-answer-the-chief) |
| [Bot's turn](#boardbots-turn-bots-turn) | row tap | [Session drawer](#boarddrawer-session-drawer) |
| [Bot's turn](#boardbots-turn-bots-turn) | Finished fold | [Finished sessions](#boardfinished-group-finished-sessions) |
| [Finished sessions](#boardfinished-group-finished-sessions) | row tap | [Session drawer](#boarddrawer-session-drawer) |
| [Playbooks card](#boardplaybooks-playbooks-card) | the kebab on a playbook | [Playbook row menu](#boardplaybook-menu-playbook-row-menu) |
| [Playbook row menu](#boardplaybook-menu-playbook-row-menu) | Delete | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Leftover worktrees card](#boardworktrees-leftover-worktrees-card) | See changes | [Changes overlay](#codechanges-overlay-changes-overlay) |
| [Leftover worktrees card](#boardworktrees-leftover-worktrees-card) | Remove | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Your turn](#boardyour-turn-your-turn) | session row | [Session drawer](#boarddrawer-session-drawer) |
| [Your turn](#boardyour-turn-your-turn) | Answer | [Answer the chief](#boardanswer-sheet-answer-the-chief) |
| [Session drawer](#boarddrawer-session-drawer) | the steer row | [Drawer steer row](#boarddrawer-steer-drawer-steer-row) |
| [Session drawer](#boarddrawer-session-drawer) | kebab | [Drawer menu](#boarddrawer-menu-drawer-menu) |
| [Session drawer](#boarddrawer-session-drawer) | Terminal | [Session overlay](#terminaloverlay-session-overlay) |
| [Session drawer](#boarddrawer-session-drawer) | Chat | [Chat pane](#chatoverlay-chat-pane) |
| [Drawer steer row](#boarddrawer-steer-drawer-steer-row) | Restart | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Drawer menu](#boarddrawer-menu-drawer-menu) | Stop | [Confirm dialog](#chromeconfirm-dialog-confirm-dialog) |
| [Done today](#boarddone-done-today) | File a fix | [File a fix sheet](#boardproof-fix-sheet-file-a-fix-sheet) |
| [Settings page](#settingspane-settings-page) | the groups | [Settings rows](#settingsgroups-settings-rows) |
| [Settings page](#settingspane-settings-page) | a document row | [Document sheet](#settingsdocument-document-sheet) |
| [Settings page](#settingspane-settings-page) | the Data structure group | [Data structure group](#settingsdata-structure-data-structure-group) |
| [Settings page](#settingspane-settings-page) | Coding agent | [GitHub Copilot sheet](#settingscopilot-github-copilot-sheet) |
| [Settings page](#settingspane-settings-page) | Chief | [Chief sheet](#settingschief-chief-sheet) |
| [Settings page](#settingspane-settings-page) | GitLab | [GitLab sheet](#settingsgitlab-gitlab-sheet) |
| [Settings page](#settingspane-settings-page) | Speed limits | [Performance sheet](#settingsperformance-performance-sheet) |
| [Settings page](#settingspane-settings-page) | Serve over | [Serve over sheet](#settingsserving-serve-over-sheet) |
| [Settings page](#settingspane-settings-page) | Speech to text | [Speech to text sheet](#settingsspeech-speech-to-text-sheet) |
| [Settings page](#settingspane-settings-page) | Local hub | [Local hub sheet](#settingshub-local-hub-sheet) |
| [Settings page](#settingspane-settings-page) | Password | [Set password sheet](#sharedset-password-set-password-sheet) |
| [Settings page](#settingspane-settings-page) | API tokens | [API tokens sheet](#settingstokens-api-tokens-sheet) |
| [Settings page](#settingspane-settings-page) | Folders | [Folders sheet](#settingsfolders-folders-sheet) |
| [Settings page](#settingspane-settings-page) | Passkeys | [Passkeys sheet](#settingspasskeys-passkeys-sheet) |
| [Settings page](#settingspane-settings-page) | Terminal | [Terminal sheet](#settingsterminal-terminal-sheet) |
| [Settings page](#settingspane-settings-page) | Diagnostics | [Diagnostics sheet](#settingsdiagnostics-diagnostics-sheet) |
| [Data structure group](#settingsdata-structure-data-structure-group) | a database row | [Data structure sheet](#settingsdata-structure-sheet-data-structure-sheet) |
| [GitHub Copilot sheet](#settingscopilot-github-copilot-sheet) | preset kebab | [Launch preset menu](#settingspreset-menu-launch-preset-menu) |
| [Chief sheet](#settingschief-chief-sheet) | model | [Chief model menu](#settingschief-model-menu-chief-model-menu) |
| [Chief sheet](#settingschief-chief-sheet) | Chief prompt | [Document sheet](#settingsdocument-document-sheet) |
| [Folders sheet](#settingsfolders-folders-sheet) | a source's kebab | [Skill source menu](#settingsskill-source-menu-skill-source-menu) |
| [Folders sheet](#settingsfolders-folders-sheet) | a folder's kebab | [Chat folder menu](#settingsoutbox-menu-chat-folder-menu) |
| [Screen view keys](#keysscreen-screen-view-keys) | Screen view | [Screen view](#screenview-screen-view) |
| [Composer keys](#keyscomposer-composer-keys) | keys button | [On-screen keys](#terminalkeys-popover-on-screen-keys) |
