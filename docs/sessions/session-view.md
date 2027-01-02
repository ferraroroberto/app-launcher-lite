# Session view — reference

The session view is the launcher's main interaction surface for a running Copilot session: one full-screen overlay over the Coding tab with two modes, **Terminal** and **Chat**, and a shared bar. This page is the durable reference; the README links here.

Session routes keep the full app's `/api/claude-code/...` path prefix; the name is historical and every route serves Copilot sessions here.

Contents: [Opening a session](#opening-a-session) · [The shared bar and menu](#the-shared-bar-and-menu) · [Quit session](#quit-session) · [Restarting a session](#restarting-a-session) · [Terminal ⇄ Chat](#terminal--chat) · [Chat mode: reading](#chat-mode-reading) · [Changed files](#changed-files) · [Links](#links) · [Sub-agents](#sub-agents) · [Live refresh](#live-refresh) · [Loading older and newer turns](#loading-older-and-newer-turns) · [Answering a question the agent asks](#answering-a-question-the-agent-asks) · [Resuming a session](#resuming-a-session) · [Sending from Chat](#sending-from-chat) · [Detached sessions](#detached-sessions) · [Rename](#rename) · [Reader and its limits](#reader-and-its-limits) · [Not ported yet](#not-ported-yet)

## Opening a session

The Coding tab's Sessions card lists running sessions on the Team OS conversation row: the title and one line of `folder · model · status · age · up uptime`. The model is the short name the session runs now (absent when unknown); the status word and last-activity age are the Board's own. Chips appear only for exceptions: the Board's `needs you` or `stalled`, a red `down`, and `detached`. The row shows no avatar and nothing about which agent runs it. Before the ⋮ menu sits a status mark with no legend (its words are the tooltip and accessible name): a spinner while the agent's turn is in flight, a blue dot when the turn ended and it waits for you, a red dot from a Quit session until the row leaves, a question mark when the status cannot be read, and nothing for an idle or detached session (the chief's `standing by` is idle). On a touch screen a row swipes right to Quit and left to Copy link; with a mouse the whole row highlights on hover. A name too long for the row or the session view's header ends in … and can be read whole by hovering it with a mouse, which shows a popover. A tap or click on the row, its name included, always opens the session; a touch screen has no tap-to-reveal.

The row's ⋮ menu offers **⌨ Terminal** (full-control rows only), **💬 Chat**, **✏️ Rename**, **Copy path**, **🔗 Copy link** ([which link](#copy-link)), **↺ Restart** ([what it does](#restarting-a-session)), **⇊ Compact**, **⇊ Compact and quit** ([what it does](#compact-and-quit)) and **Quit session**, in three blocks with a divider between each (open, manage, end). It holds the commands for managing many sessions at once; every one of them is also in the session view's menu under the same name, and **Interrupt** is only there, because judging what an agent is doing means opening the session. Tapping the menu never opens the session. **Tapping the row** opens the view in the mode it was last viewed in:

- A session never opened before starts in Chat, or in Terminal when **Settings › Sessions › Open in Chat** is off (`open_sessions_in_chat`, on by default). On a desktop browser, Terminal is in the page, or in the PC window with **Open in a new window** on (`open_sessions_in_window`, off by default); the row's ⋮ menu has **Open in new window** on demand, desktop browser only.
- A detached row opens in Chat.
- The Board's drill-down drawer offers the same four actions.

### Opening a conversation from another app

Another fleet app links to a Copilot conversation as `https://<launcher>/#resume/<conversation-id>`, or `#resume/<conversation-id>?project=<coding project id>` when it knows the project. Opening the link shows that conversation in this session view, and the browser's Back returns to the app that linked it (the hash is cleared once read, so a reload never re-runs it). The page loads the link's code only when its hash is such a link.

- One call, `GET /api/claude-code/resolve-conversation/<id>`, finds the conversation's folder (`~/.copilot/session-state/<id>/`), the Coding project whose folder its `workspace.yaml` names as `cwd`, and the live session already on it. The project hint names the project only for a conversation that records no folder.
- **A live session on that conversation opens as it is.** No second session starts: a resume launch re-checks under a per-conversation lock and refuses with a 409 when one is live. A session is on the conversation when its `--resume <id>` launch flags or its event log say so. Where neither names it (several sessions share a folder), the `inuse.<pid>.lock` files a running Copilot process keeps in the conversation's folder still say a process holds it. The link then pairs that process with its session by start time, and when it can't, the toast says the conversation is already running and nothing is launched.
- **Otherwise it launches that project resumed** (`copilot --resume <id>`) in the page and opens the new session. The launch skips the pull gate, since it reopens work in the folder it already ran in.
- An unknown id, a folder that is not a Coding project, and a conversation nobody has typed in yet each get their own toast. An unreadable session list is a 503, and nothing launches while it is unreadable.
- The link carries the id only, never a token; the route keeps the Tailscale and passkey gate of every session open.
- Timing: the server logs `resolve-conversation <id8>: … (located N ms, total N ms)` and the page logs `[resume-link] live|launched <id8>: overlay open in N ms` to the console. On this box the resolve takes under 15 ms.

## The shared bar and menu

The bar carries ‹ back (labelled *Back to Team*, *Back to Board* and so on: it returns to the tab the view was opened from, scrolled where it was, and to Code after a link straight to a session), the title, an icon-only **Terminal ⇄ Chat** toggle and the **⋮** menu:

Session commands come first, from the mildest to the most destructive, then what only shows something, then **Quit session** last. The names match the main app (app-launcher); its Hand to chief, Release from chief and Background tasks have no counterpart in Lite.

- **Interrupt** — for a session with a terminal. It sends Ctrl+C, Copilot CLI's interrupt, over the live terminal's input channel (the on-screen keys' route), so the agent stops its current action and the session stays open. The toast says the key went in, that nothing was sent because no terminal is connected yet (a view opened straight into Chat connects it on the first Terminal tap), or that an Interrupt tapped again within 4 seconds was held back. Probed on Copilot CLI 1.0.129: Esc does not stop a running tool call; one Ctrl+C cancels it (*Operation cancelled by user*) and leaves the prompt; one Ctrl+C on an idle session changes nothing, and so does a second about 3 seconds later, but two back to back make Copilot exit.
- **Compact · Compact and quit · Restart** — as on the row. The chief gets its own Restart and no Compact and quit.
- **Rename · Copy link** — always. **Copy path** — for a session with a folder.
- **Quit session** — always.
- **Hide steps** (or **Show steps**) and **Hide automatic** (or **Show automatic**) — while Chat shows.
- **Full screen** (then **Exit full screen**) — outside the wide desktop layout. The session view takes the whole screen: the tab pill and the installed app's header band hide, and where the browser offers the Fullscreen API (Edge, Chrome on Android; not iPhone Safari) its own bars hide too, as with **Settings › Full screen**. Tapping it again or leaving the session puts them back; while the Settings switch is on, the browser stays in full screen.
- **Changed files** and **Links** — in either mode.
- **Sub-agents** — once Chat has read a sub-agent of the session ([Sub-agents](#sub-agents)).
- **Download snapshot** — in either mode ([Download snapshot](#download-snapshot)).
- **Compact** — in either mode, for a Copilot session whose input route is open. It sends `/compact` through the same `/input` path as Chat's Send and toasts the host's verdict (*Compact: Sent…*). Verified on Copilot CLI 1.0.114: a bare `/compact` runs on an idle session, and sent while a turn is running it waits and runs when the turn ends. A `/compact <focus>` is not probed, so the item never sends one.

The phone's floating tab bar hides while the session view is open.

## Compact and quit

**Compact and quit**, on a full-control Copilot session other than the chief's, sends `/compact`, waits for it to finish and then quits the session through the ordinary Quit session path. The row reads `compacting…` meanwhile. The wait runs on the server, so a locked phone does not drop the quit.

The finish is the `session.compaction_complete` event with `trigger` `manual` in the session's event log. A compaction that does not succeed, or records nothing within ten minutes, leaves the session running and a toast says why; so does a webapp restart during the wait. Nothing is sent when no single event log matches the session, or while it waits on a question, permission or plan dialog, which the typed Enter would answer.

## Copy link

**Copy link**, in a sessions-list row's ⋮ menu and in the session view's, copies the session's provider URL when it has one, because that link keeps working after the launcher is closed and from any network; the toast names which link went to the clipboard. The server resolves it per agent as the session's `web_url`, for full-control rows only. A link can come after the view is open, so on a phone-sized view the sessions list keeps being read under it until the link is there or cannot come.

- **Claude:** the `claude.ai/code/...` URL captured from the terminal.
- **Copilot:** `https://<host>/copilot/tasks/<task id>` (for example `https://ghe.example.com/copilot/tasks/<task id>`). The host is the one the Copilot CLI is signed in to, github.com included, and `copilot_web_url_prefix` overrides the prefix ([config](../setup/config.md)). On a github.com sign-in the link opens the session's task page for the signed-in owner (probed on a session in a GitHub repository), the same form the CLI's own copy-link action builds. The task id is `mc_task_id` in the session folder's `workspace.yaml`, which Copilot writes when the session is shared remotely (the **Remote session** setting, or `/remote on`). It is not the session id the folder is named by: GitHub's task API answers "not found" for that one (probed on CLI 1.0.114). Whether the built link opens on a GitHub Enterprise host is `unknown`: no such account has been tried.
- **Otherwise** (no task id, no signed-in host and no override, a detached session): the launcher's own `?session=` link, and the toast says it works only while the launcher runs, on the tailnet.

## Download snapshot

**⋮ → Download snapshot** keeps a session as documentation: one self-contained `.html` file, named `<repo>-<session title>-<YYYYMMDD-HHMM>.html`, saved to the device that asked. It is built in the browser from the Chat view's own read routes, nothing is stored or uploaded, and the launcher is not needed to open it.

The tap reads the transcript back to its first line, then opens **Snapshot ready**; **Save file** downloads it. The second tap is deliberate: iOS drops a download that starts after the reading has been awaited.

- **What is in it:** your messages, the agent's replies in full and the questions it asked with their answers. Tool calls, tool results and their output, thinking, harness lines, sub-agent traffic and files the agent sent are left out.
- **Header:** repo, session title, when the snapshot was taken, when the conversation started and ended, the model (`unknown` when the session reports none), the launcher's `?session=` link and, when the session has one, its web link ([Copy link](#copy-link)).
- **Chat / Terminal switch.** Chat is drawn by the app's own renderer with the matching rules of the app's stylesheets, light or dark as the reader's device prefers; **Hide automatic**, when on, keeps those turns folded. Terminal is the same messages as text. It is rebuilt from the transcript, not copied from the screen: Copilot draws in the full-screen buffer, which keeps no scrollback and mixes tool output with the replies.
- **No script, no request.** The switch is two radio buttons and a Content-Security-Policy refuses every fetch; only a link you tap goes anywhere.

A page that cannot be read fails the whole snapshot with a toast, so a file never silently lacks the start of a conversation. A long message whose full text cannot be fetched stays, marked as cut short, and the header counts it.

## Quit session

Quit session asks Copilot to quit with its own command (`/exit`) so its shutdown hooks run, waits briefly for a clean exit, then force-terminates. The window always closes; there is no confirm, from a menu, a swipe or the Board drawer alike (the chief is the exception). The command is typed as three separate keystrokes with a beat between them — Esc, the command, then Enter — because a burst lets a TUI that binds Alt-keys read Esc plus `/` as one meta key and swallow the slash, or race the harness's slash-command popup.

Every stop, resume and hand-off answers the tap at once: a pending toast shows before the request is sent, and a repeat tap on the same target sends nothing while the first is in flight. The toast is replaced by the outcome — *done*, *failed* with the server's reason, or *not confirmed* when the request outlives 20 seconds or the connection dies with no answer. A timeout never reads as success.

## Restarting a session

**Restart**, in the row's menu or the session view's (after a confirm), stops a live Copilot session and starts it again on the conversation it holds, in the same folder, under the same name, label and manual title. It is for a session that is stuck or needs a fresh process without losing its history. `POST /api/claude-code/sessions/{sid}/restart` reads the conversation id from the live session before the stop (an ended Copilot drops the lock and hook row that name it), quits the process gracefully with a kill after 8 seconds, then spawns `copilot --resume <id>` with the session's own launch flags: model, effort, context and permissions stay; its first prompt and any earlier resume token are dropped, so a resumed conversation never replays its opening request. The new process has a new session id, and an overlay showing the old one closes.

The route refuses with a 409 that names the reason and leaves the session running when the session is detached, has already ended, is the chief (which has its own Restart), belongs to an agent with no resume path, has no recorded conversation yet, or its conversation folder is not on this PC. A spawn that fails after the stop says the session was stopped and its conversation is saved. Like every route that spawns a session it needs the PC itself or the tailnet plus a passkey, and a second restart of the same session while one runs is refused.

## Terminal ⇄ Chat

Switching modes never reconnects or reloads anything: the live terminal keeps its socket and scrollback while Chat is up, and Chat keeps its loaded pages while the terminal is up. A segment the session cannot offer is greyed and a tap says why (*Detached session — no terminal*). For the terminal itself see [Interactive terminal](interactive-terminal.md).

## Chat mode: reading

Chat shows the session's whole conversation as a chat-style list, read from Copilot's `events.jsonl` (`src/transcript_flavors/copilot.py`):

- **Every time says how old it is**, in your own local day: the clock alone today, *Yesterday · 07:36 PM*, else the date alone (*Dec 9*, with the year when it isn't this one). That covers the prompt's foot, the turn header, a question card, a step run's line, the queued-messages sheet and the edit labels in Changed files. Hovering shows the full date and time; on the phone a long-press puts it in place of the label for a few seconds. A view left open past midnight relabels itself on its next live read. A downloaded snapshot is read later, so its messages carry the full date and time.
- **Your prompt** is a right-aligned bubble with its time, a copy button and a fold chevron.
- **The agent's turn** is one block: everything it does until your next prompt sits under a single header with the agent's icon and name, the time, copy and a collapse chevron. URLs in text are clickable.
- **Steps** — tool calls with their results, thinking and harness plumbing are folded per run into one quiet **step line**: the run's newest step in plain words, then muted counts (*Edited 3 files, ran 2 commands, read main.js*), the edits' total `+N −M`, a `N failed` chip and the run's duration. Opened, each item hangs off a thin rail: a command as a `$` block with its output, an edit as its diff, anything else as a card. Everything is drawn as text, never markup. **Hide steps** in the ⋮ menu leaves a plain you-and-agent exchange.
- **Hide automatic** folds turns nobody typed (the chief's doorbell line, and a hold its hooks put on a turn end) into a slim *N automatic turns ›* divider. The server marks such a prompt; the client never decides. A hold is recognised by Copilot's own record of it, the `agentStop` block just before the prompt, never by its wording, so the same text typed by hand stays visible.
- **Edited N files** — a turn that edited files ends with a card listing each file with an A / M / D badge and its `+N −M` (first 3 shown, then **Show N more**). It appears once the turn is over, counts only successful steps and opens [Changed files](#changed-files) on **This turn**.
- **File chips** — a file a reply names is a chip whose menu opens, downloads or diffs it ([File chips](#file-chips)).
- **Edit steps open as their diff**: added lines green, removed red. Copilot's recorded edit text carries no file position, so its diffs show no line-number gutter and separate hunks with `⋯`. A page carries at most 80 lines of each step's diff; **Show full diff** fetches the rest, capped at 200 KB.
- **Failed tool calls** are marked with a red glyph and a `failed` chip.

## File chips

A reply that names a file, in a code span or as a bare path in its text, shows a **file chip** there when the file is one this session edited or one the launcher may show: the code chip in the accent colour, with a file glyph and the file's name (plus a line reference such as `:12` when the reply gave one). A folder the launcher may show gets a chip with a folder glyph, whose tap opens the [folder view](#folder-view). A file chip's tap opens its menu, with the file's full path as its header:

- **Open** shows the file in the app: an image in the lightbox, a PDF in a new tab, Markdown and HTML in the viewer (HTML without scripts, as a sent file is), and any other text file as one listing (cut at 200,000 characters; Download has the whole file).
- **Download** saves it under its own name.
- In the viewer, a text file also has copy buttons above Download: **Copy raw** and **Copy rendered** for Markdown, one **Copy** for HTML or plain text. A copy puts the file's exact source (the rendered Markdown as rich text where the clipboard allows it) on the clipboard and says *Copied*, or says why it could not.
- **Show changes**, only for a file this session edited, opens its diff in [Changed files](#changed-files): on **This turn** when the chip's own turn edited the file, as its Edited card row does, otherwise on the whole session.
- **Copy path** copies the full path.

The menu is read-only: nothing in it writes, renames or deletes.

- **Where a file may come from.** The session's folder, a worktree of it (a sibling folder named `<project>-wt-<N>`), the `outbox_scratch_roots` folders ([config.md](../setup/config.md)), and the machine's top-level temp folder (`C:\tmp` on Windows, `/tmp` elsewhere). A relative name is taken against the session's folder. **Settings › Folders › Open files anywhere on this computer** (`outbox_allow_any_local_path`, off by default) widens this to any file or folder on a local drive, for the chips, the folder view and the session and Job outboxes alike; while it is off, a refusal for a file it would open names it. The checks are the outbox's ([Files an agent sends to Chat](interactive-terminal.md#files-an-agent-sends-to-chat)): the path is fully resolved, `..`, symlinks and junctions included, before it is compared with those folders, and a worktree folder counts only as it resolves, so a `<project>-wt-<N>` junction to another folder admits nothing. Images, PDF, Markdown, HTML and archives are typed by their bytes as a sent file is; any other extension opens only when its bytes are UTF-8 text. 15 MB at most, 25 MB for HTML.
- **Secret files.** A path the [folder view](#folder-view) hides is refused for Open and Download too, by its resolved path and before the file is read: both ask one rule, spelled out under **Hidden** there. The rule goes by names and by what a repo declares, so a secret kept under another name is not recognised; it covers the file chips and the folder view, not [Changed files](#changed-files). app-launcher keeps a counterpart rule.
- **Never opened, with the setting on.** Wherever the path sits, judged on the resolved path: `.env` files; SSH keys and the `.ssh`, `.aws`, `.azure`, `.gnupg`, `.kube`, `.docker`, `.oci` and `gcloud` folders; browser profiles (Chrome, Edge, Brave, Firefox and the rest by their folders, and any folder holding a profile's `Local State`, `Login Data`, `key4.db` or `cookies.sqlite`); credential stores (`glab`, `gh` and Copilot CLI sign-ins, the Windows credential folders, keys, certificates and password databases); this app's own `config/`, certificates, config and password files and the GitLab token location; and every network or device path, mapped drives included. Each refusal says which. The **Secret files** and **Hidden** rules still apply to the chips and the folder view. The list goes by names and places, so a secret kept under another name elsewhere is not recognised. app-launcher keeps a counterpart rule.
- **Out of reach or missing.** A code span holding a path with a folder that the launcher won't open (outside those folders, not there, too large, a secret file, or a type it won't show) is a muted chip; its menu greys Open and Download and its header says why, and nothing is read. Any other name it can't open stays a plain code chip.
- **How it is asked.** Each name is checked once per open Chat, in batches, by `POST /api/claude-code/sessions/<id>/files/probe` (a stat, with no read of the file asked about); the bytes come from `GET .../files/raw?path=…` (`&download=1` for an attachment) when a chip is tapped. Both are Tailscale + passkey, like the transcript. A chip's tap fetches the bytes ahead of the choice for a file up to 5 MB, because iOS drops a download or a new tab started after a wait. A file created after the reply that named it was checked links once Chat is reopened.
- **Edited files link by name**, and only when the name is unambiguous: the reply's text must be the file's whole path, or its name with any of the folders above it (`styles.css`, `static/styles.css`), that no other edited file also ends with. In plain text a run is a chip only if it looks like a path, with a folder or an extension.
- **"Edited" means the steps Chat has loaded.** A file edited on an older page links once that page is loaded.
- Copy and read-aloud take the reply's own text, so chips change neither. The Team OS conversation viewer has no chips.

### Folder view

A folder chip opens the folder itself, on every device. It lists the entries, folders first, with each one's size and date. A sub-folder opens in place and **Up** returns, never above the chip's own folder; the phone's back gesture closes the view. Each entry and the folder have a copy-path button. On the launcher's own computer (a loopback connection) the primary button is **Open in Explorer**; everywhere else it is **Copy path**, and the server refuses to start Explorer for a remote caller.

- **What opens.** Text, Markdown and code up to 1 MB, HTML up to 5 MB (without scripts), images and PDF up to 15 MB, in the same viewer the file chips use. Anything else is listed as *not viewable*; a file whose bytes turn out to be binary is refused when tapped.
- **Reach.** The file chips' folders and path checks. An entry whose link or junction resolves outside them is left out.
- **Hidden.** Files named `.env*`, `*.key`, `*.pem` or a credentials file (`credentials` in the name, with no extension or a data one such as `.json`, `.yaml` or `.txt`), plus the names the fleet's secret scan flags (`*secret*`, `*token*.json`, `*credential*.json` and `*config*` with a `.json`, `.yaml`, `.yml`, `.toml` or `.ini` extension, sample and example copies excepted), plus password data files by name, and whatever a repo holding the path declares in its `.fleet.toml` `[install.migrate] secrets` (backups of those too), for files and folders alike: never listed, never served. A `.fleet.toml` that can't be read shows nothing below it. In the folder view only, a text file holding a recognisable credential (the scan's token shapes) is also refused when opened. The view says how many entries it hid.
- **Limits.** 500 entries a folder, with the rest counted. Read-only, and read only when opened, never polled: `GET .../files/folder?path=…` and `GET .../files/folder/raw?path=…`, with `POST .../files/folder/open` for Explorer, all Tailscale + passkey.

## Changed files

The ⋮ menu's **Changed files** lists every file the session's edits created, modified or deleted, in the same panel as the Coding tab's Show diff. The session ⋮ menu also holds **Show repo diff**: that same panel on the checkout the session runs in (its worktree when it has one), read-only, with a note that it is git's view of the whole checkout and so includes work from outside this session. **Changed files** is the session's own work; **Show repo diff** is everything git sees.

- Each file carries an **A** (created), **M** or **D** badge and its `+N −M`; tapping it shows the session's edits to it in order, drawn like Chat steps. A failed step counts nowhere.
- It is **built from the transcript**, so it still works once the work is committed or a worktree is removed. **D** for a file an edit step touched is best effort: it usually means *edited and no longer on disk*.
- **Files a shell command wrote** (`Set-Content`, `echo >`, a script, a formatter) leave no edit step, so the newest window also reads `git status` of the session's folder and adds each file the transcript did not name, marked **from git status**. Only files modified since the session's first transcript timestamp count, so work already in the tree before the session is not attributed to it; a file the shell deleted cannot be dated, so git status leaves it out (the next point covers the commands the fold can read). Its row shows git's difference against `HEAD` (which includes any earlier uncommitted work in that same file), not edit steps, and the summary line says what was read: transcript and git status, or transcript only because the folder is not a git repository, git did not answer, or the transcript has no start time. Work already committed leaves git status, so only the transcript still shows it. A resumed session keeps its original start.
- **Shell removals and moves.** A recorded `rm`, `git rm`, `mv` or `git mv` lists its file as **D**, or **R** with *renamed from*, hinted *via* the command; a failed command lists nothing, and a path outside the session's folder is ignored. The command text is all there is, so a path that depends on the shell (a glob, a variable, `xargs`, `find -delete`) is not guessed: the list says *A shell command may have removed or moved files this list can't name*, with a **Show repo diff** button. Only those four commands are read; PowerShell's own `Remove-Item` and `Move-Item` are not.
- It reads one bounded window of the transcript (the newest part on open); **Load older** reads the next window and merges it.
- Copilot's `edit` and `create` tools are recognised; its `apply_patch` tool is not yet, so such edits are missing from the list.
- **Diff | File** — an opened file starts on its diff; **File** shows it as it is on disk now (JSON pretty-printed, code with line numbers and light token colours, anything else as text). **Preview** renders HTML (empty-sandbox frame, no script) and Markdown (escape-first renderer). The absolute path shows under the switch with **Copy path**.
- **Open on PC** shows only when the page runs on the PC itself (never on the phone) and opens the file in VS Code, or selects it in Explorer; it never opens a file's default app, which would run a changed `.bat` or `.ps1`.
- Opened from a turn's Edited card, the panel starts on **This turn**; **Whole session** switches to the full list.

## Links

The **Links** sheet lists the URLs in your prompts and the agent's replies, grouped **GitLab**, **Servers & previews** (localhost, LAN, tailnet hosts) and **Other**, each group folded to its name and count, newest first. Only what was *said* is listed: a URL inside a tool call, result or command output is not. A link mentioned ten times is one row.

- Each link is looked up server-side when the sheet opens for a real title: a GitLab issue or merge request through `glab` (unverified live), any other link by its page `<title>`, read through `safe_outbound`, which refuses this PC, the LAN, tailnet addresses and cloud metadata at the first request and at every redirect, so a link to a local or tailnet server keeps its URL-derived label. A lookup gives up after 3 s, the request waits at most 4 s and runs at most 40 lookups; results are cached per URL in memory. A link with no title keeps its URL-derived label.
- Nothing credential-shaped is shown: a URL with `user:password@` is skipped and a key-like query parameter (`token`, `key`, `sig`, `auth`, `code`) or a long opaque value is dropped.
- It is folded from the transcript, reads one bounded window per request (**Read more** for older), and survives the session ending.

## Sub-agents

When the agent hands work to a sub-agent (Copilot's `task` tool), Chat keeps the two conversations apart. The main conversation shows only your prompts and the main agent's turns, plus one **Sub-agent** line where each one was launched, with its name and a chip while it runs or after it failed. Tapping the line, or **⋮ → Sub-agents** and a row, opens that sub-agent in place of the main chat, as a nested agent: the prompt it was handed, its steps and its replies, under a bar of its own. Back returns to the main agent exactly where you left it, scroll position, open cards and draft included (and to Terminal, when it was opened from there).

- **What the bar and header show.** The sub-agent's name, model, context use and AI credits, then its kind, mode, task and status, reasoning effort, tool calls, tokens and run time. Each is shown only when the log carries it: Copilot does not write the totals for every run, and a run too long to read whole shows no context or credits, since they would be wrong. A figure that rounds to nothing reads `<1%` or `<0.01 AIC`, never 0.
- **Its ⋮ menu** has the session menu's entries that apply to a sub-agent: Download snapshot, Changed files and Links cover that sub-agent alone; Show repo diff, Sub-agents (to switch to another), Hide steps and Full screen work as in the main chat. A sub-agent takes no input and has no terminal, so there is no composer and no Terminal ⇄ Chat switch, and Rename, Copy link, Compact, Stop and Stop and kill stay on the main agent's menu.
- **A sub-agent run takes none of the main chat's page.** A page's turn limit and byte budgets count the main agent's lines only, so a long run leaves the page as full of your turns as before it. The live read and the activity line pass over a sub-agent's lines too, so their cost follows the main agent's turns, not the length of a batch: a later batch shows as soon as it is launched. The page still reads at most 16 MB of the log: a longer run can leave a page short, or empty, with older turns one load away.
- **Loaded only when opened.** The list reads the launch records alone. Opening a sub-agent makes one read; while it is open, the chat's own [live read](#live-refresh) asks for it too (`agent`, `agent_after`, `agent_rev`) and carries only what it wrote since, so there is no request or timer of its own, and going back stops it.
- **How events are told apart.** Measured on Copilot CLI 1.0.129: every event a sub-agent writes carries a top-level `agentId`, and the main agent's carry none; `data.parentToolCallId` (the launching call's id) is also on its turn markers and is read when `agentId` is absent. `subagent.started`, `subagent.completed` and `subagent.failed` give the name, the mode (sync or background) and the status. The session's turn state (`copilot_turn.py`) leaves a sub-agent's events out by the same rule.
- A waiting question, plan or permission prompt is closed only by the main agent's prompt or abort, never by a sub-agent's.
- **Nothing is hidden on a guess.** A sub-agent event whose agent the log never started stays in the main conversation, folded as a sub-agent step, and the server logs it once.
- The list rides on every page and live read the chat already makes (`subagents`, only for a session that has one), so a background sub-agent's line turns done without a poll of its own. One conversation's first read is `GET /api/claude-code/sessions/<id>/subagents?agent=<id>`, Tailscale + passkey like the transcript; it reads at most 16 MB of the log from where the sub-agent started and keeps at most 2 MB of its lines, and says so when it stops early.
- The Board drawer's last exchange is the main agent's too: a sub-agent's reply is never quoted as the session's.

## Live refresh

The conversation keeps itself up to date while you read, with no pull-to-refresh:

- **Only for the chat you are looking at.** A window showing Terminal fetches no chat, a closed view fetches nothing, and a backgrounded tab does one catch-up fetch when you return.
- **Incremental.** Only what the agent appended is fetched and added at the bottom, so scroll position and open tool-call groups are undisturbed. An unchanged session costs one file-size check.
- **A session that ends** stops refreshing and says so.
- **A session that moves to another history file** (a resume, `/clear`) reloads the chat from that file. A read asked for while that page is loading (a pull, the check after a send, a returning tab) waits for it and starts from the position the page reached.
- **The turn in progress** shows as one line in the bottom strip (`⏱ 15:02 · 10 actions · Running Bash`): elapsed time since your last message, the tool calls made, the newest step. While sub-agents run it reads *2 sub-agents running* in the step's place, also after the main agent has replied and only background ones are left. A log nobody has written to for two minutes counts as interrupted, so the line goes. It rides the refresh read, so it costs no request.

A pull up past the bottom forces the live read now and says *No new messages* when there are none; a pull down at the top loads older turns. Leaving and reopening the session re-reads it from scratch, which also restarts a refresh that stopped after repeated network failures.

## Loading older and newer turns

The newest turns load first in bounded pages; **Load older** (or scrolling to the top) pulls in the previous page. One tap always surfaces an older prompt or reply: a huge line is charged only 64 KB against the page's 2 MiB budget (capped at 16 MiB of real reads per request), the phone keeps fetching up to 8 pages or 2.5 s until a turn arrives, and when the file start holds only tool calls the list ends on *Start of transcript — no older messages*.

## Answering a question the agent asks

A Copilot `ask_user` call shows in Chat as a question card: its message, then one section per field with numbered options and a typed answer, or a text or number box. A lone single-choice question answers on a tap; anything else has a **Submit** button. Defaults start picked, and a text or number may stay empty beside other fields, as in the terminal. A typed answer keeps its line breaks (Return adds a line) and may be up to 20,000 characters, as may a plan's change note; past that the field says how far over it is and nothing is sent. Answered, declined and cancelled questions stay as history with the picks marked.

**Several calls in one turn.** When the agent issues two or more `ask_user` calls at once, Copilot shows them one at a time, oldest first (probed on 1.0.129), and Chat follows it: the oldest waiting card is the one you can answer, and each later one reads *Next: answer the question above first* until the ones before it have their results. The launcher refuses an answer to a later call and types nothing.

`POST .../answer` types the answer into Copilot's own form. It first checks that the call is still the one the terminal is showing, the oldest the event log leaves waiting. It then goes one field at a time: read the terminal's screen, write what brings the field to the answer, read it again, and press Enter only once the screen shows exactly that. It then checks the Enter was taken: the submitting Enter is pressed once more when the question is still waiting and the form still shows the same answer (an earlier field's is not pressed twice). Copilot scrolls an option list that does not fit the terminal, down to a single row and with no scroll mark, so any unbroken run of the field's options with the cursor in it counts, and a row scrolled out of sight is walked to before its tick is trusted. A short terminal shows only the first line of a wrapped option, the highlighted one included, so a cut highlighted row counts when its text can be no other option. A question long enough to push the form's heading off the screen counts when its own end is still above the field. A phone's terminal can be too short for the form: once the cursor reaches Other, Copilot opens its text box below the list and the list leaves the screen. So while an answer is typed the PTY is made tall enough for the whole form (its question, its tallest field and the box), and afterwards given back the size it had, unless the phone set another one meanwhile. When the Terminal view or another device takes the size back mid-answer, the route makes room once more. A form the screen does not plainly show (another tab, a scrolled timeline, a list with a gap or without its cursor) is refused with nothing sent, and the refusal says to try again or answer it in the terminal. A failure after a write locks the card and says which it was: partly sent, typed but not accepted (Enter never pressed), or Enter pressed and ignored. The route reports `confirmed` once the event log shows the question closed, else `unconfirmed`, and the agent's result landing in the transcript is the card's confirmation.

A question the card cannot represent (an unknown field type, an empty form) says to answer it in the terminal, and a detached session's card points at the PC console, since Chat cannot see its screen. Under **autopilot** Copilot declines `ask_user` by itself within a second, so the card shows it as declined. The shapes and keys were probed on Copilot CLI 1.0.117, the scrolling on 1.0.121 and the short phone terminal on 1.0.122 (`src/transcript_flavors/ask_user_question.py`, `src/session_view/screen/ask_form.py`).

## Resuming a session

A launch with **Resume** on opens Copilot's own `--resume` picker over the PTY in Terminal (or in the detached console on the PC); the launcher never builds a session list of its own. A non-interactive run (`copilot -p`) resumed with `--session-id` keeps its context (verified on CLI 1.0.105).

## Sending from Chat

The same composer as the terminal — a tall predictive textarea plus a button grid — is docked under the chat. **➤ Send** posts to the session's input route and the sent turn appears through the live refresh. Ctrl+Enter (⌘+Enter on a Mac) sends on a desktop keyboard; plain Enter inserts a newline.

### What the toast says

| Toast | Meaning |
| --- | --- |
| *Sent* | The session-host confirmed the submit, or Enter went in with nothing to verify it. For the second, Chat then looks for up to 15 s for a new turn carrying the text, or the agent going busy. |
| *Sent, but the agent hasn't picked it up* (red) | That look found neither; the text goes back into the box. |
| *Sent, not confirmed: typed into the PC console* | A detached session has no transcript to check. |
| *Queued* | The agent was busy; Enter goes in once it settles. |
| *Not submitted* (red) | The text reached the agent but Enter never did. |
| *Send failed* | The terminal never echoed it, the console did not take it, or the session exited. The text is kept to retry. |

### Queued messages

A message sent while the agent works waits in the agent's input box until the session-host presses Enter. Copilot has its own queue: the session-host presses its enqueue key (Ctrl+Q) within seconds, so the message leaves the input box for Copilot's *Queued* block and runs when the turn ends. A **N queued** chip above the composer counts those messages. **Discard** is offered only for an agent whose queue was probed (`queue_edit` in `src/agents.py`); Copilot is not, so its queued messages are listed as *can't be removed from here*. Sending text identical to a message still pending asks first (*Already queued*).

### Keyboard, attachments and keys

- The **image button** stores a file next to the project and adds its path to the message for review; it works for a detached session too.
- The **⌨ keys** drive a full-control session's terminal even while Chat shows, once Terminal has been shown for that session. A detached session has no terminal, so they are greyed.

## Detached sessions

A detached session of the PC reads exactly the same from the phone, because Chat never needs the launcher's terminal capture. **Send** types the text into the session's console window on the PC and presses Enter. Delivery is unconfirmed by design: a detached console has no output stream to read, so the API reports `delivered: "unconfirmed"` and the toast says *Sent, not confirmed*. A tap on a greyed Send says why, and a stale session-host answers *session-host restart needed* with the running build's sha. A newline becomes a soft line break in the composer; the submitting Enter goes in separately after a short settle.

## Rename

The ⋮ menu's pencil opens **Rename**. Saving a name sets the launcher's title, kept whole (up to 500 characters), and also names the Copilot session itself, so Copilot's resume list shows it, cut to 60 characters ending in `...` when longer. The webapp writes `name` and `user_named: true` into the session's `workspace.yaml` in Copilot's session store (`src/session_view/conversation/copilot_name.py`). It never types a rename command into the terminal, because typed input can miss its Enter or interrupt a running turn. A running Copilot keeps the written name through later turns and on exit. A session whose Copilot folder cannot be matched keeps the launcher title only, and clearing the name leaves Copilot's own name as it is. A Board session whose issue title is known before launch is named at spawn through Copilot's `--name` flag, which syncs its native resume picker. Remote access is not a launch flag: with Settings > GitHub Copilot > **Remote session** on (the default) Lite sets the two Copilot user settings that share each new session before it starts ([docs/setup/config.md](../setup/config.md)), and `/remote show` typed in a session reports it as shared through a Mission Control environment. Probed on CLI 1.0.114: `/remote on` typed in a session is refused with *Incoming account connections are disabled* while those settings are off, `/remote show` prints an environment id and not a link, and the CLI records no per-session remote state a card could read (`session.start` carries `remoteSteerable:false` on a shared session). A card therefore shows no remote chip; Settings shows whether Copilot's own setting is on.

## Reader and its limits

| Agent | Reads | Tool failures recorded |
| --- | --- | --- |
| GitHub Copilot CLI | `events.jsonl` | some — a tool that could not run is recorded; a shell command that merely exits non-zero is not |

An opened card whose call is unmarked says the outcome was never recorded. A session with no history file and one whose file cannot be read say so in different words (*No transcript found* versus *Couldn't read the transcript*). A live Copilot session's log is found through, in turn, the path its hook row records, the folder its Copilot session id names (the row's key), the conversation a `--resume <id>` launch names, and the folder whose `workspace.yaml` matches its directory and start time, or, for a resumed launch whose folder predates the launch, one a Copilot process locked at that start or whose log records a `session.resume` then. A conversation picked after the launch (the `--resume` picker, `/resume`) stays in its original folder while the launch's own folder holds no turn, and Copilot writes nothing to the picked one before the next prompt; the `inuse.<pid>.lock` files one process keeps in every folder it opened name it, and the folder opened last is the one read, so a resumed session shows its whole history. The transcript reads name their log (`log_id`), and the chat reloads when it changes. A Claude session is not affected: Lite launches no Claude and reads no Claude transcript. This holds whichever link named the launch's folder, a hook row included. When none holds, the line names the link that failed: the recorded file is gone, no log is linked yet, the resumed conversation has no log on this PC, the picked conversation could not be identified, or no folder matches; the webapp log records the link once per session, and again when it changes.

## Not ported yet

`/compact` with a focus argument is **unknown**, not working until proven: `copilot/scripts/copilot_probe.py` records each capability against the installed CLI version, and a result from another version does not count for it. Plan approval in Chat is not built. The Chat view shows a context ring, and the Board's `.proof/` reports are written by Lite's lane skills ([Board](../jobs/board.md#the-columns-and-their-data-sources)). The doorbell's composer keys are verified on CLI 1.0.114 ([Board](../jobs/board.md#the-chief)). Verified on CLI 1.0.105: interactive and `-p` sessions fire the four hooks (`sessionStart`, `userPromptSubmitted`, `agentStop`, `sessionEnd`), and `events.jsonl`'s `session.usage_record` carries `inputTokens` and `maxPromptTokens`.
