# App Launcher Lite 🚀

An experiment: the full [app-launcher](https://github.com/ferraroroberto/app-launcher) with **GitHub Copilot CLI** as the only coding agent and **GitLab via `glab`** as the only forge. It is built and tested on one PC and installable on any Windows machine. From a phone (Android Chrome first, iOS still supported) you can open a live terminal into a Copilot session in any project folder, launch registered apps, fire one-shot or scheduled scripts, invoke team-os skills, and watch a four-column kanban of GitLab issues plus live agent sessions.

The Copilot side lives in this repo's [`copilot/`](copilot) folder: the hooks (session state for the Board), the chief's helpers and the `glab`-based issue skills (`/issue-start`, `/issue-yolo`), installed by `copilot/install.py`. A machine that still runs the old companion repo [fleet-config-lite](https://github.com/ferraroroberto/fleet-config-lite) moves over with [docs/migrating-from-fleet-config-lite.md](docs/migrating-from-fleet-config-lite.md).

Stack: FastAPI + vanilla-JS PWA, Windows-only (ConPTY via pywinpty), Python 3.12+; Node.js optional (with it the server bundles the page's JavaScript in the background after start, so a phone loads it faster: [docs/cache-hygiene-asset-hashing.md](docs/cache-hygiene-asset-hashing.md)). Two processes behind a tray icon: the webapp on `:8465` and a detached PTY session-host on `:8466` that survives webapp restarts.

## Status

What runs and what does not is stated plainly, so nothing reads as working that was never observed.

**Runs and is tested here** (unit suite, browser suite, screenshot baseline on the build PC): the five work tabs plus Settings, the live PTY terminal and detached sessions, the Apps registry, Jobs with Task Scheduler under `\AppLauncherLite\`, the Team OS skill launcher, the Board's session columns, auth (bearer token, password, passkey), remote access, and the Copilot launch flags.

**Verified on Copilot CLI 1.0.105:** interactive and `-p` sessions both fire the four hooks (`sessionStart`, `userPromptSubmitted`, `agentStop`, `sessionEnd`); `events.jsonl` carries `session.usage_record` with `inputTokens` and `maxPromptTokens`; `--max-ai-credits` exists; `-p` plus `--session-id` resumes with context kept; the ask tool is `ask_user`.

**Verified on Copilot CLI 1.0.112:** `sessionStart` `additionalContext` reaches the model, `agentStop` `decision: block` forces another turn, and `preToolUse` `permissionDecision: deny` stops the tool call (`copilot/scripts/copilot_probe.py`).

**Verified on Copilot CLI 1.0.114, end to end through the launcher:** the chief answers in the Board chat, raises a Board question that shows on the plan card and clears when answered, dispatches a lane with its brief on the command line, and opens a plain session in a project with no issue. A Copilot session in a folder it does not trust yet shows the trust prompt on the Board, where one tap answers it.

**Verified on Copilot CLI 1.0.117:** `ask_user` waits for an answer in an interactive session and its form's keys are the ones the Chat question card types ([docs/session-view.md](docs/session-view.md#answering-a-question-the-agent-asks)); under autopilot Copilot declines it by itself. A background shell (not detached) that finishes wakes the idle interactive agent.

**Unknown (not yet verified live):**

- GitLab, in part: [docs/gitlab.md](docs/gitlab.md#verified-live-and-not) is the one list of which reads and writes are verified live and which are not.
- On Copilot CLI: `/compact` with a focus argument (a bare `/compact` is verified on 1.0.114, idle and queued at turn end) and `/remote on` typed from the launcher. `copilot/scripts/copilot_probe.py` records each item against the installed CLI version; a result from another version does not count for it, and a live run whose own `session.start` names another version, or none, is recorded `unknown`.
- An Android Git client (MGit) clone, push and PC-side fetch, see [docs/gitlab.md](docs/gitlab.md#working-from-an-android-git-client). The Android Chrome device checks (install, safe areas, gesture bar, keyboard) passed on the owner's phone; versions were not given ([docs/android.md](docs/android.md)).

**The chief works** from this repo's `copilot/` folder (`fleet_config_dir`, shown as the Copilot folder in Settings): it holds the chief helpers (`chief_ops.py`, the chief skill, the plan, journal and mailbox files, the guard hooks), and the chief session runs in it. The hooks that write the Board's session state are installed from there too, by `copilot/install.py`. The chief is one long-lived Copilot session that reads the Board, writes its plan and journal, dispatches lanes, opens plain sessions, stops them and raises questions for the owner; the Board shows its card, plan and answer sheet. Turn on Settings > Chief > Doorbell to have a lane's news wake an idle chief (verified on Copilot CLI 1.0.114); with it off, that news waits for the fallback check or the owner's next message. A lane builds in a worktree and needs `git` to reach GitLab without a prompt; the installer's checklist asks git itself and reports `ok`, `missing` or `unknown`. Run one lane end to end on a new computer before relying on it ([docs/fresh-machine-checklist.md](docs/fresh-machine-checklist.md)). See [docs/board.md](docs/board.md#the-chief).

**Also in `copilot/`:** the probe script, plan and journal, the mailbox, `chief_ops`, the guard hooks, compaction verbs (the session menu's **Compact** sends a bare `/compact`, verified on Copilot CLI 1.0.114), the merge verb (`glab mr merge --auto-merge`, [details](docs/gitlab.md#merging)), worktrees, claims and sweep, drain, owner checks, the weekly [handover distill](copilot/docs/chief.md#the-handover), and Jobs feeding the chief (a failed run's mailbox event and the `rerun_safe` re-run).

**Session view:** the Chat view reads Copilot's transcript and shows a context ring, the Remote session setting shares sessions, **Download snapshot** saves a chat as [one offline file](docs/session-view.md#download-snapshot), and **Copy link** gives a session's Copilot web view ([which link](docs/session-view.md#copy-link); `copilot_web_url_prefix`, e.g. `https://ghe.example.com/copilot/tasks/`, overrides the derived one).

**Visual proof:** the lane skills store a before and after report for a merged UI change on this PC, and its Done card offers **Proof** ([what is written and when](docs/board.md)).

**Dropped from the full app** (not documented, not planned): Telegram (no job alerts; only the login lock-out alert can send through it), Life OS, inspiration, OCR/TTS, the other agents' usage and quota tiles, the context filter, other coding agents (Claude, Codex, Antigravity, Pi, Grok), GitHub Actions CI cards on the Board (GitLab pipelines have their own row), screen time, the remote power guard, process auto-restart, the PC health row, the perf ledger and timings, fleet scope and `/delegate`.

## Quick start

```bat
git clone https://github.com/ferraroroberto/app-launcher-lite
cd app-launcher-lite
setup.bat        REM creates .venv, installs requirements, creates missing configs; safe to rerun (-WhatIf lists, changes nothing)
tray.bat         REM tray icon -> webapp :8465 + session-host :8466
```

A fresh PC, an update, a move from an older copy and an uninstall: [docs/install.md](docs/install.md).

First-run configuration, in order (the whole path with a proof command per step: [docs/fresh-machine-checklist.md](docs/fresh-machine-checklist.md); CLI install steps: [docs/installing-agent-clis.md](docs/installing-agent-clis.md)):

1. **Copilot CLI** — install GitHub's `copilot` CLI and log in (`/login` inside a session). The Coding tab disables its launch button until `copilot` resolves on `PATH`.
2. **glab** — install [glab](https://gitlab.com/gitlab-org/cli) and run `glab auth login` against your GitLab host, or give Lite a personal access token ([sign-in](docs/gitlab.md#sign-in)); Settings > GitLab tests the connection. The Board's issue columns shell out to `glab api` on demand.
3. **Settings tab** (or `config/webapp_config.json`) — set **Projects dir** (the folder whose child directories the Coding tab lists), **GitLab group** (Board queries; subgroups included) and **GitLab host** if self-hosted. Copy `config/webapp_config.sample.json` to `config/webapp_config.json` to start from the template.
4. **Copilot hooks and skills** — `setup.bat` offers the install; or run `.\.venv\Scripts\python.exe copilot\install.py`. It writes only under `~/.copilot` (or `$COPILOT_HOME` when set; the hooks, skills helpers and webapp resolve the state folder the same way): the hooks (they write `~/.copilot/app-launcher-lite-state/sessions-state.json` for the Board) and the issue skills the Board's ▶/⚡ buttons invoke. `--uninstall` removes exactly that again, and `--what-if` lists every change first. It is plain Python, so a machine that only allows signed PowerShell scripts runs the same command; `copilot\install.ps1` forwards to it where scripts may run. A machine whose issue skills live in a repo of its own sets Settings > Chief > **Skills folder**. Step-by-step for each case: [copilot/docs/install.md](copilot/docs/install.md). Already running fleet-config-lite: [docs/migrating-from-fleet-config-lite.md](docs/migrating-from-fleet-config-lite.md).
5. Optional: `config/config.json` (from `config.sample.json`) for `tailnet_host` and the webapp embed section; `config/apps.json` (from `apps.sample.json`) for the Apps registry.

**Phone access and auth.** Loopback always passes; non-loopback callers need a bearer token (`scripts/gen_token.py`, stored as `auth_token`). An optional login password (`python -m src.password set`; it stores only a salted hash in the git-ignored `config/app_password.json`) lets a fresh device swap the password for the token; the route answers `429` with `Retry-After` after six wrong passwords from one client (the PC itself is exempt). Terminal-grade routes (live PTY, transcripts, team-os private files, screen view) are additionally **private-network-only and passkey-gated**: they are refused over a public tunnel, and on a trusted network (Tailscale's CGNAT range or an allowlisted VPN subnet, see [Remote access](#remote-access--tailscale-or-any-vpn)) they require a WebAuthn platform passkey enrolled via the tray menu's **Enroll device (5 min)**. HTTPS comes from any `cert.pem`/`key.pem` pair in `webapp/certificates/`; `scripts/gen_tailscale_cert.py` is the Tailscale provisioner, checked on boot. An optional Cloudflare named tunnel (`scripts/webapp_tunnel_named.bat`) exposes only the non-terminal surfaces.

**Web server.** The webapp runs on Hypercorn, which speaks HTTP/2 to browsers over that TLS. A cold phone launch fetches many static files, and over HTTP/1.1 they queue for the browser's six connections per origin; HTTP/2 carries them all over one connection. Clients that offer only HTTP/1.1 (the tray's health probes, a tunnel) still get HTTP/1.1, and uvicorn stays as an HTTP/1.1-only fallback (the `server` key in [docs/config.md](docs/config.md)).

## The tabs

Five work surfaces plus Settings, in one tabbed PWA at `/`. A one-screen index per tab is in [docs/features.md](docs/features.md).

### Coding

Lists every child directory of `projects_dir` (`projects_ignore` globs hide folders). One tap launches a **GitHub Copilot CLI** session in that folder, either as a launcher-owned ConPTY streamed live to the phone (typing, compose bar, paste, image attach, Ctrl-keys, scrollback) or as a **Detached** console window on the PC (listed and killable, but no phone terminal). **Resume** re-opens Copilot's own `--resume` session picker. GitLab, GitHub and Other fold by origin, ★ favorites first; a repo-issues button links to the project's GitLab issues page; running sessions can be renamed and stopped from the list. Launch flags come from the Copilot settings (see [Copilot models and flags](#copilot-models-and-flags)). Session reference: [docs/session-view.md](docs/session-view.md), [docs/interactive-terminal.md](docs/interactive-terminal.md).

The Usage card's menu (tap the card) opens **History** beside Usage details, a dashboard of what the projects shipped: lines added and removed from each project's local `git log`, and merge requests merged and issues opened and closed from GitLab, by day, week or month. It answers from a cache and re-reads only when asked: [docs/history.md](docs/history.md).

The **Team mirrors** card (closed by default) publishes a project to a team repo as one clean snapshot commit with no personal history: link a team repo once, preview the files, the privacy scan (what matched, with **Publish anyway** for a reviewed hit) and the drafted PR text, then publish and merge, or open the PR only. The preview says when a project's checkout is behind its origin and can fast-forward a clean one ([docs/team-mirror.md](docs/team-mirror.md)).

A small **CPU reading** in the Coding header answers "is the PC loaded?": muted at rest, amber after about 30 s at or above 70%, red at or above 90%, and `–` when the server could not sample. Tapping it lists the busiest process groups by name and cores used, never paths or command lines, and shows the PC's private IP at the top with a Copy button (`src/private_network.py`; `Unknown` when it cannot be read). One shared sampler (`src/system_load.py`) feeds it, only while a page is asking. With a [known hub](docs/config.md#hub-address), the sheet also shows the local hub's verdict (a Health row, ports in use, memory commit, the top five memory users, disk load) and a dot on the reading for watch or needs-action; the hub does the measuring and Lite reads its cached answer in the background, so a slow or hung hub delays nothing and reads `Not confirmed` with the reason ([config](docs/config.md#machine-health)).

The **Usage** card at the top of the Coding tab shows the Copilot allowance used this month: a bar for the share of the plan's allowance, a tick for the share of the month gone, under or ahead of pace, and the reset date. The figures are the plan's own, as the Copilot CLI last cached them, so every machine and VS Code count; when they cannot be read the card shows `unknown` with the reason and names Settings > Coding agent > **Monthly allowance** (default 300 AI credits) as the allowance. A footnote counts this PC's credits today from the CLI's usage log (`~/.copilot/session-store.db`). The cached figure is a snapshot the CLI does not renew on every prompt, so once this PC has used more than it counts since then, the footnote says when it was fetched; usage already logged by then that exceeds it reads `unknown` (an old entry, or another account's). The server answers from memory and reads both in the background (`src/copilot_usage.py`), so the card never slows the page.

### Apps

The registry in `config/apps.json` (gitignored; sample committed): one row per launcher `.bat`, each with a `kind` of `streamlit`, `webapp`, `tunnel` or `tray`. One tap spawns the bat detached; the Running panel lists live instances with their listening ports and per-instance stop. `kind: tray` rows are also auto-started at tray boot. **Scan for new apps** (Settings) walks `apps_scan_root` for candidate bats; leave it empty to scan nothing. Next to another launcher install on the same PC, keep it empty or point it at a folder holding only this install's apps, or the scan lists the other install's trays. A pre-change `apps.json` is kept as `config/apps.json.bak-<date>` (gitignored via `config/*.bak-*`).

### Jobs

Remote-fireable scripts backed by `config/jobs.json` (empty by default; sample committed; never a copy of another install's `jobs.json`, whose scheduled rows would run the same scripts twice). A job is defined once (script path, typed params, optional schedule) and every trigger (phone tap, scoped-token URL, Task Scheduler slot, webhook, chain) funnels through one executor that writes a uniform run record. Schedules materialise under `\AppLauncherLite\` in Windows Task Scheduler. Full reference: [docs/jobs-tab.md](docs/jobs-tab.md).

### Team OS

Surfaces the skills of the engine checkout at `team_os_dir` (skills live under `<team_os_dir>/.github/skills`; `.claude/skills` is read too, and `.github` wins on a duplicate name; a skill folder or `identity/` that is a link into a skill pack is followed). One tap spawns a Copilot session whose working directory is the engine and that auto-invokes `/<skill>`, with the same PTY/detached/resume options as the Coding tab and a per-launch model combo. Pinned skills lead, then the most recently launched (when this app last launched it), and a **Running** card reopens a skill's live sessions in one tap. A **weekly recap** tile shows the recap's freshness and launches the `/weekly-recap` review. The private-content browser (context, memory, examples, conversations) is private-network and passkey gated and path-jailed to `team_os_dir` and the targets of its skill and identity links.

### Board

A kanban over four computed columns: **Backlog** (open GitLab issues across `gitlab_group`), **Bot's turn** (live sessions working or idle), **Your turn** (sessions awaiting input, the number that matters) and **Done** (issues closed today). A finished lane worktree is removed when its lane closes; the rest wait on its **Leftover worktrees** card. GitLab data is fetched server-side through `glab`, never as part of the 5 s poll's read: the ↻ button refreshes it, and so does the server, at most once per 5 minutes while a Board is viewed. The Other lane also shows a `CI failed` row for a project whose default-branch pipeline is red, and `CI unknown` when its pipelines cannot be read ([docs/board.md](docs/board.md#red-pipelines)). Tapping a session card opens a drill-down drawer (last exchange plus a reply straight into the live PTY); a Backlog card whose repo exists locally carries **▶ Start / ⚡ YOLO** buttons that spawn `/issue-start N` / `/issue-yolo N`. Full reference: [docs/board.md](docs/board.md); the forge side: [docs/gitlab.md](docs/gitlab.md).

### Settings

Directories (projects dir and ignore globs, apps scan root, team-os dir), GitLab group and host, Copilot launch defaults, terminal scrollback, **Start App Launcher Lite at log on** (Startup-folder wrapper, no admin needed), **Speech to text**, a **Text size** control (Small / Default / Large, persisted in the browser), Save and **Scan for new apps**, edit mode, a **Screen → View live** row (the PC's desktop, live; see [docs/screen-view.md](docs/screen-view.md)), and a machine status readout. A second card mints **job-scoped API tokens** (safe to bake into a Stream Deck button URL; each fires only its chosen job; the raw token is shown once). The light/dark toggle sits in the page header; passkey enrollment is deliberately started from the PC tray menu, not from the phone.

**Performance** (Settings) makes every poll spacing, thread pool and cache limit adjustable, with Standard and Light machine presets and a read-only health line, and applies a change without a restart ([docs/performance.md](docs/performance.md)).

**Data structure** (Settings) shows the tables and links of Lite's own databases, read-only and never a row of data ([docs/features.md](docs/features.md#settings)).

**Diagnostics** saves the last 15 minutes, hour or 3 hours of every Lite log to one redacted, time-ordered text file on the PC and offers it for download; `.\.venv\Scripts\python.exe scripts/launcher.py diagnostics --minutes 60` does the same from the command line ([docs/diagnostics.md](docs/diagnostics.md)).

**Prevent lock** (Settings › This PC, off by default) keeps the PC from locking for being idle: while on, Lite moves the pointer 1 px every 15 s and holds a keep-awake request; it never clicks, skips a beat after real input and changes no power setting ([docs/prevent-lock.md](docs/prevent-lock.md)).

### Speech to text

Settings > Speech to text turns on the record button in the Board chat and the session composer: tap it, speak, tap again, and the transcript lands in the box for review before you send it. A local hub shows the text as you speak ([details](docs/config.md#streamed-dictation)). Audio goes to `<base URL>/audio/transcriptions` in the OpenAI shape, so the endpoint is the [local hub](docs/config.md#hub-address) or any OpenAI-compatible host you set, with an optional model name and API key. **Test connection** reports `reachable`, `refused` or `unknown` for the saved endpoint; it proves a server answers, and only a real recording proves transcription. With the switch off no record button shows. The browser needs microphone access, which on a phone means the secure (Tailscale HTTPS) address. The recorder offers mp4 before webm because the hub's parakeet and whisper backends cannot decode a browser's webm take; for the hub, set the model to `parakeet-tdt-0.6b-v3` (see its `GET /v1/models`).

Each take is also saved on this PC while you record and kept for the retention window (`speech_keep_recordings_hours`, 24 hours by default, 0 for none), so a closed page or a failed transcription loses no audio: Settings > Speech to text > **Recent recordings** plays a kept take, transcribes it again and copies the text. A take is kept as the same 16 kHz mono WAV the page uploads, so a retry needs no conversion; an older MP4 take is converted in the browser first, and a take the browser cannot decode fails with the browser's own reason in its row.

## Configuration

The only `.env` setting is an optional `GITLAB_TOKEN` ([sign-in](docs/gitlab.md#sign-in)). Committed samples live next to each gitignored real file in `config/`: `config.sample.json`, `webapp_config.sample.json`, `apps.sample.json`, `jobs.sample.json`. The full key reference is [docs/config.md](docs/config.md). A missing file means defaults. A `webapp_config.json` that is there but cannot be read also loads as defaults, and then the webapp answers only the PC itself, saying why on the page and in `webapp/webapp-warnings.log`, until the file is fixed and the app restarted. The keys you set on a fresh machine:

| File | Key | Default | Effect |
| --- | --- | --- | --- |
| `config.json` | `webapp.port` | `8465` | The one place the webapp port is set; the tray, `scripts/launcher.py webapp`, the `.bat` and `.ps1` scripts (through `python -m scripts.webapp_port`), the restart check, the tray's single-instance mutex and `GET /api/config` all read it. |
| `config.json` | `webapp.session_host_port` | `8466` | The one place the loopback PTY session-host port is set; the webapp, the tray, `restart-session-host.ps1` and the session-host spawn all read it. Must differ from `webapp.port`. |
| `config.json` | `tailnet_host` | `""` | Last-choice address for the Apps tab's Open and Copy URL, used when neither the page's host nor a private address is known ([Apps](docs/features.md#apps)). May stay empty. |
| `config.json` | `task_namespace` | `AppLauncherLite` | Task Scheduler folder the Jobs tab registers under, read at startup. |
| `webapp_config.json` | `projects_dir` | repo's parent | Folder whose child dirs the Coding tab lists. |
| `webapp_config.json` | `team_os_dir` | sibling `../team-os` | Team OS engine root: where its sessions start and the one place the tab reads. |
| `webapp_config.json` | `gitlab_group` | `""` | GitLab group the Board reads (subgroups included); a personal (user) namespace does not work. Empty keeps the panel dormant with a Settings hint. |
| `webapp_config.json` | `speech_enabled` | `false` | Shows the record button in every message box. Off, no record button shows anywhere. |
| `webapp_config.json` | `speech_base_url` | `""` | Any OpenAI-shaped speech server, empty for the local hub; audio goes to `<base>/audio/transcriptions` as 16 kHz mono 16-bit WAV, which every such server reads. Live dictation records the WAV as PCM straight from the microphone (so iPhone Safari, whose own recording it cannot decode, still sends WAV), falling back to converting the recorded take; Settings > Recent recordings converts a kept take in the browser; and only an upload that still arrives in another shape is converted with ffmpeg when it is on PATH, else refused as an unsupported format. Settings' Test connection sends a short test recording and reports Transcribes only when it comes back transcribed. |
| `webapp_config.json` | `speech_model` | `""` | Model name sent with each upload; omitted when empty. |
| `webapp_config.json` | `speech_api_key` | `""` | Bearer key sent when set. A secret: kept in the gitignored file and never returned by the API. |
| `webapp_config.json` | `speech_keep_recordings_hours` | `24` | Hours each dictation take stays on disk under the gitignored `webapp/recordings/`, from 0 (keep none) to 720. Older takes are pruned at start-up and when a new take begins, but never while the file cannot be read, since the window is then unknown. |
| `webapp_config.json` | `gitlab_host` | `""` | Self-hosted GitLab (rides glab's `GITLAB_HOST`). Empty means glab's default context. |
| `webapp_config.json` | `sessions_state_file` | `~/.copilot/app-launcher-lite-state/sessions-state.json` | Session-status file written by the session-state hook (`copilot/hooks/`). |
| `webapp_config.json` | `copilot_models` | `["gpt-6-luna", "gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol", "mai-code-2-flash"]` | Model ids the pickers offer. Edited here, read-only in the UI. |
| `webapp_config.json` | `auth_token` | `""` | Bearer token required from non-loopback callers; empty means the gate is off. |
| `webapp_config.json` | `tailnet_allowlist` | `[]` | Extra IPs/CIDRs allowed on terminal routes beyond loopback and the Tailscale range. |
| `webapp_config.json` | `terminal_allow_private_lan` | `false` | Trust every private-network address on terminal routes (a PC with no Tailscale on a trusted LAN); Settings › Terminal has the switch. |
| `webapp_config.json` | `screen_allow_private_lan` | `false` | Also trust them for the screen view; needs the row above on. |
| `webapp_config.json` | `webauthn_rp_id` / `webauthn_origin` | `""` | Passkey relying party; both empty turns the passkey gate off. |

## Copilot models and flags

`src/launching/flags.py::build_copilot_flags()` turns the persisted knobs into the `copilot` argv:

- **Explicit model ids are tenant-gated.** `copilot_models` is a config list, not a hardcoded set; what an account offers varies, so edit it per install. An unavailable id falls back to auto and prints one line in the PTY at launch.
- `--model` is emitted only for a non-empty explicit id; `""` and `"default"` both mean "let Copilot pick (auto)" and omit the flag.
- `--effort` (`copilot_effort`) is emitted **only alongside an explicit model**; the auto model rejects it ("does not support reasoning effort configuration").
- `--context` (`copilot_context`) is emitted for `default` and `long_context`, omitted for `""`.
- `copilot_skip_permissions: true` adds `--allow-all`; `copilot_autopilot: true` adds `--autopilot`.
- Resume launches splice Copilot's native `--resume` ahead of the same flags, so Copilot renders its own session picker.

## Ports and processes

| Port | Process | Owner |
| --- | --- | --- |
| `:8465` (`webapp.port`) | FastAPI webapp (HTTPS when a cert pair exists in `webapp/certificates/`) | Tray; killed and reclaimed by `tray.bat --restart`. |
| `:8466` (`webapp.session_host_port`) | PTY session-host (loopback only, never network-reachable) | Spawned **detached** from the tray subtree; **excluded** from the restart reclaim sweep; re-adopted by the fresh tray. |

- **Side by side with another launcher.** Set `webapp.port` and `webapp.session_host_port` in `config/config.json` to two free ports; nothing else changes. `tray.bat`, `--restart`, `scripts/restart-session-host.ps1`, the restart check and the tray's single-instance mutex (`Global\app-launcher-lite-<webapp port>-tray`) all read those two values, so none of them touches `:8465` or `:8466` and each install's tray runs next to the other. Keep `apps_scan_root` empty or scoped to this install's apps.
- **Updating:** `git pull --ff-only`, then `tray.bat --restart`. No tracked file needs a local edit: ports live only in the ignored `config/config.json`, and under `AllSigned` the repo's scripts start through `src/launching/ps_script.py`, so nothing is signed in place.
- **`tray.bat --restart`** is the canonical restart: an orphan-proof reclaim-then-start through the vendored `scripts/tray_lifecycle.ps1`. It **preserves live Coding/PTY sessions**; the session-host is deliberately not touched. From a shell, or an agent, run `.\.venv\Scripts\python.exe -m src.launching.restart_check restart` (same in Git Bash, PowerShell and cmd): it runs the bat by absolute path and exits non-zero unless a new process is serving `HEAD`. A bare `tray.bat --restart` is not found from any shell here (`NoDefaultCurrentDirectoryInExePath`); type `.\tray.bat --restart`.
- A change under `src/session_host.py` or `app/webapp/session_host/` is **not live** until `:8466` itself restarts. `GET /api/version` reports a `session_host` block whose `stale_relevant` field scopes staleness to session-host-relevant paths; `true` means such a change is merged but not yet running. The one supported restart is `.\.venv\Scripts\python.exe -m src.launching.ps_script scripts\restart-session-host.ps1 -Confirm` (it starts under any execution policy, `AllSigned` included), operator-only because it kills every live PTY; the build line's restart sheet runs the same script and shows the live session count first ([docs/run-troubleshooting.md](docs/run-troubleshooting.md)). Details: [docs/restart-and-liveness.md](docs/restart-and-liveness.md).
- The tray menu offers open/copy-URL (local, remote, Cloudflare), webapp restart, passkey enrollment, status and quit. **Copy Tailscale URL** uses the name the Tailscale CLI resolves.
- Boot autostart (Settings toggle) drops a self-logging `AppLauncherLite.bat` wrapper into the user's Startup folder; each login attempt leaves breadcrumbs in `webapp/startup.log`.

## Verifying changes

- **Pre-ship gate:** `C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1`. It boots its own disposable webapp and session-host (no tray needed, no live sessions touched) and runs byte-compile, the non-browser suite, the ratchets, a diff-routed browser slice and the screenshot baseline. Stages and rules: [docs/verification.md](docs/verification.md).
- **Dev-loop smoke against the live tray:** `.\scripts\run-e2e.ps1` (sets `LAUNCHER_E2E_LIVE=1`; a bare `pytest tests/e2e` without the opt-in env vars exits with a guard message so ad-hoc runs cannot hit the webapp the phone is using).
- **Brand assets:** this repo commits app-launcher's rendered PWA/tray icon set verbatim. `.\.venv\Scripts\python.exe scripts\gen_icons.py` verifies the committed copies still match an app-launcher checkout (sibling `..\app-launcher`, or `--upstream`) and exits non-zero on drift; `--sync` copies the changed ones over for review. It is not part of the gate.
- **CI:** `.github/workflows/e2e.yml` runs the same gate for every PR and push to `main`. Advisory, not required; the local gate is the contract. See [docs/ci-github-actions.md](docs/ci-github-actions.md).

## Remote access — Tailscale or any VPN

Nothing in the launcher requires Tailscale; it is the zero-config default. The terminal gate is plain IP-based (`app/webapp/middleware.py::client_in_tailnet`): terminal-grade routes accept loopback, the Tailscale CGNAT range `100.64.0.0/10` and every entry in `tailnet_allowlist`. The `tailnet_*` names are historical; the values are generic.

**With Tailscale** everything works out of the box, and `scripts/gen_tailscale_cert.py` provisions a browser-trusted HTTPS cert for the MagicDNS name. Android Chrome needs that HTTPS to install the PWA ([docs/android.md](docs/android.md)).

**Without it (any VPN or LAN):**

1. **`tailnet_allowlist`** — add the VPN's client subnet (for example `"10.8.0.0/24"`) or individual client IPs. This alone unlocks the terminal-grade routes. On a trusted home or office LAN, `terminal_allow_private_lan: true` does the same for every private address; the bearer token and passkey still apply.
2. **`tailnet_host`** (`config.json`) — the hostname or IP the phone reaches this PC on. Only the last choice for the Apps tab's Open URLs ([Apps](docs/features.md#apps)); opening the launcher by that name already makes Open use it.
3. **HTTPS** — Settings > Connections > **Serve over** picks HTTPS, HTTP or Both (HTTPS on the app's port plus plain HTTP on `serve_http_port`, default 8475; if another program holds that port the start logs one warning, serves HTTPS only and the sheet says so), applied at the next restart; Automatic, the default, is HTTPS when a pair exists. With no pair, **Create certificate** writes a self-signed one for this PC's names into `webapp/certificates/` and never replaces an existing pair. The phone needs nothing installed: after its browser's warning (Advanced, Proceed) the page is HTTPS and recording works, but install as app, the service worker and passkeys still need a trusted certificate. Any `cert.pem` + `key.pem` pair also works (a private CA, `mkcert`); `gen_tailscale_cert.py` is only the Tailscale provisioner, and its boot-time renewal check no-ops on other certs.
4. **Passkeys** — set `webauthn_rp_id` (the bare hostname from step 2) and `webauthn_origin` (the full https origin). WebAuthn requires HTTPS on that exact hostname.

Either way, the public Cloudflare tunnel stays terminal-refused; the live terminal never rides a public edge.

## Deploying to another computer

This repo alone installs on any Windows machine. The GitLab steps are verified on gitlab.com only.

The ordered checklist, each step with its proof command: [docs/fresh-machine-checklist.md](docs/fresh-machine-checklist.md). The notes below are what to verify on the new host.

1. **Clone and install.** Run `setup.bat` (venv and deps) and answer `y` to the Copilot install, or run `.\.venv\Scripts\python.exe copilot\install.py` yourself as in [Quick start](#quick-start) (it renders the Copilot hook config into `~/.copilot/hooks/` and junctions the skills into `~/.copilot/skills/`). Restart any open Copilot session afterwards; hook configs load at CLI startup only. An update is `git pull --ff-only` here: the hooks and skills are junctions and paths into this checkout, so no second repo is involved.
2. **glab against your GitLab host.** `glab auth login`, set `gitlab_host` and `gitlab_group` in Settings, then validate one real response shape: `glab api "groups/<group>/issues?state=opened&per_page=1"`, comparing fields with the fixtures in `tests/unit/board/test_gitlab_client.py`. If the instance returns a different shape, fix the fixtures and `src/clients/gitlab.py` together. See [docs/gitlab.md](docs/gitlab.md).
3. **Copilot login and model gate.** Log the `copilot` CLI in, then check which ids of `copilot_models` the account offers and trim the list to the real set. If none is available, set `copilot_model` to `""` (auto).
4. **Team OS engine.** Point `team_os_dir` at the engine checkout whose `.github/skills` (and `.claude/skills`) the Team OS tab should list. Skills can live in a separate pack: link each skill folder (and `identity/`) from the engine's skills folder to the pack, and the tab lists and reads them through the link; Copilot discovers whatever sits in `~/.copilot/skills/`, so the same links make them invocable from every Copilot session (including Board ▶/⚡ launches). The tab reads only `team_os_dir` and those link targets.
5. **Verify the hooks.** Confirm `~/.copilot/app-launcher-lite-state/sessions-state.json` appears after a `copilot -p "hi" --allow-all-tools` run, and again after an interactive session. On Copilot CLI 1.0.105 both fire the four hooks; re-test after each `copilot update`.
6. **Auth and boot.** `scripts/gen_token.py` (bearer token, required before terminals connect), optionally `python -m src.password set` and a passkey; flip the boot-autostart toggle in Settings and check `webapp/startup.log` on the next login. No Tailscale? Follow [Remote access](#remote-access--tailscale-or-any-vpn).
7. **Probe the real-agent reconnect.** No e2e test runs the reconnect-replay check against a real `copilot` boot (the suite uses a lightweight stub child). Where a real `copilot` echoes a typed marker end to end, add a scenario to `tests/e2e/terminal/test_terminal_reconnect.py`'s flow that types a marker, drops the WebSocket and asserts the marker count in the xterm buffer does not grow after the reconnect.

## Bringing features over from app-launcher

app-launcher keeps growing. This repo tracks it through the `[upstream]` watermark in `.fleet.toml` and the `/upstream-sync` skill, which surveys merged upstream work and ports each item through the normal issue workflow. Anything that depends on a dropped agent or forge is skipped or adapted to Copilot and GitLab.

## Documentation

| Doc | What it covers |
| --- | --- |
| [docs/features.md](docs/features.md) | One screen per tab: what each does. |
| [docs/config.md](docs/config.md) | Every config key. |
| [docs/diagnostics.md](docs/diagnostics.md) | Save diagnostics: what the file collects, how it is redacted, where it lands. |
| [docs/performance.md](docs/performance.md) | Settings > Performance: every speed limit, the Standard and Light machine presets, the health line. |
| [docs/board.md](docs/board.md) | Board tab: columns, `glab` reads, state-file join, drill-down, security boundary. |
| [docs/gitlab.md](docs/gitlab.md) | The GitLab side: `glab` setup, what is read and written, dual remote, an Android Git client. |
| [docs/history.md](docs/history.md) | The History sheet: the two sources, the cache, the honest states. |
| [docs/jobs-tab.md](docs/jobs-tab.md) | Jobs tab: schema, kinds, schedules, webhooks, alerting, coverage, watchdog. |
| [docs/android.md](docs/android.md) | Android Chrome as the primary phone: install, HTTPS, what to check. |
| [docs/fresh-machine-checklist.md](docs/fresh-machine-checklist.md) | A new Windows machine from nothing to a lane run end to end, one proof command per step. |
| [docs/install.md](docs/install.md) | The install playbook: fresh PC, update, migrating from an existing install, uninstall, and what `setup.bat` never overwrites. |
| [docs/installing-agent-clis.md](docs/installing-agent-clis.md) | Installing and signing in to the Copilot CLI and `glab`. |
| [copilot/docs/install.md](copilot/docs/install.md) | Installing the Copilot side: a fresh machine, migrating, a machine with its own skills repo (`skills_dir`), uninstall, and what each installer line means. |
| [docs/migrating-from-fleet-config-lite.md](docs/migrating-from-fleet-config-lite.md) | Moving a machine from the old two-repo install to `copilot/install.py`: what moves, the order, uninstall. |
| [docs/session-view.md](docs/session-view.md) | Opening, reading, answering and stopping a session from the phone. |
| [docs/interactive-terminal.md](docs/interactive-terminal.md) | The interactive terminal pane. |
| [docs/launcher-owned-pty.md](docs/launcher-owned-pty.md) | The ConPTY terminal architecture, security model and gotchas. |
| [docs/detached-stop-decision.md](docs/detached-stop-decision.md) | Why detached sessions get a single kill-style Stop. |
| [docs/screen-view.md](docs/screen-view.md) | The live read-only desktop view. |
| [docs/documents.md](docs/documents.md) | The Documents reader, grouped in sections. |
| [docs/start-here.md](docs/start-here.md) | Install and first run as steps an agent can follow. |
| [docs/quick-reference.md](docs/quick-reference.md) | How Lite works behind the screens. |
| [docs/lid-keep-awake.md](docs/lid-keep-awake.md) | Keeping the PC awake with the lid closed. |
| [docs/prevent-lock.md](docs/prevent-lock.md) | Settings › Prevent lock: a 1 px pointer nudge and a keep-awake request. |
| [docs/iphone-debugging.md](docs/iphone-debugging.md) | Debugging the PWA on an iPhone. |
| [docs/cache-hygiene-asset-hashing.md](docs/cache-hygiene-asset-hashing.md) | Content-hash asset stamping and `/api/version` build identity. |
| [docs/restart-and-liveness.md](docs/restart-and-liveness.md) | Restart recipes and how to tell a change is live. |
| [docs/run-troubleshooting.md](docs/run-troubleshooting.md) | Run-time troubleshooting. |
| [docs/job-run-state.md](docs/job-run-state.md) | The job run-state model. |
| [docs/ci-github-actions.md](docs/ci-github-actions.md) | What the CI workflow runs and why it stays advisory. |
| [docs/e2e-conventions.md](docs/e2e-conventions.md) | Browser-test conventions. |
| [docs/ux-surface-map.md](docs/ux-surface-map.md) | Every screen, menu, sheet, dialog, Settings row, gesture and key the app has, with how each is reached; generated from `docs/ux-surfaces.yaml`. |
| [docs/layout.md](docs/layout.md) | Where code goes: folders, subpackages and the declared root exceptions. |
| [docs/verification.md](docs/verification.md) | The pre-ship gate and the dev-loop commands. |
| [docs/architecture.mmd](docs/architecture.mmd) | Hand-authored Mermaid diagram of the internal structure. |

## License

MIT — see [LICENSE](LICENSE).
