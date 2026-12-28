# Quick reference

How App Launcher Lite behaves behind the screens, on one page. Each section ends in the document that goes deeper.

## Processes and ports

| Process | Port | What it is | Restart it with |
|---|---|---|---|
| Tray | none | The tray icon and menu; starts and watches the webapp | quit from its menu, then `tray.bat` |
| Webapp | `8465` (`webapp.port` in `config/config.json`) | FastAPI server and the static page, HTTPS when a pair exists in `webapp/certificates/` | `tray.bat --restart` |
| Session host | `8466` (`webapp.session_host_port` in `config/config.json`) | Owns every live terminal session, so a webapp restart does not end them | operator only: `scripts/restart-session-host.ps1 -Confirm` ends every live session |

The webapp talks to the session host over loopback, and the session host is never reachable from the network. Phones reach the webapp over Tailscale or any VPN; a Cloudflare tunnel exposes only the non-terminal surfaces. Both ports are read from the one config file, so a second install on the same computer sets two other ports and touches nothing of the first.

Confirm which build is live with `GET /api/version`: its `git_sha` must equal the checkout's `HEAD`, and `session_host.freshness` says whether the session host is behind ([restart and liveness](sessions/restart-and-liveness.md)).

## The two outside tools

| Tool | Used for | Signed in by |
|---|---|---|
| GitHub Copilot CLI (`copilot`) | every Coding and Team OS session, and the chief | `/login` inside a `copilot` session |
| GitLab CLI (`glab`) | the Board's issues, pipelines and merge requests | `glab auth login`, or a token in `.env` |

Lite has no other coding agent and no other forge. The launcher never signs in for either tool. How each is installed: [installing the agent CLIs](setup/installing-agent-clis.md); the forge's reads and writes: [GitLab](setup/gitlab.md).

## What each tab reads

| Tab | Reads | Notes |
|---|---|---|
| Coding | the folders directly under `projects_dir`, each repo's git state, the session host's live sessions | the project list is the directory listing, never a registry |
| Apps | `config/apps.json` (rows of kind `streamlit`, `webapp`, `tunnel` or `tray`), listening ports | an app's start script and port come from its row |
| Jobs | `config/jobs.json`, run history under `webapp/jobs/`, Task Scheduler tasks under `\AppLauncherLite\` | [Jobs tab](jobs/jobs-tab.md) |
| Team OS | the skills of each source in `skill_sources` (the engine checkout at `team_os_dir` when none is saved), `team_os_favorites` and `team_os_conversation_pins` (pins), the names given to conversations (`webapp/team-os-titles.json`), the launch ledger and the last-session record in the runtime data folder (last launched; the conversation Resume last reopens) | the list is read live from disk; the tab is disabled when the folder is missing |
| Board | GitLab through `glab`, the Copilot hooks' sessions state file, the chief's plan | [Board](jobs/board.md) |
| Settings | `config/webapp_config.json` for every value; Documents reads the files it lists | [Documents](interaction/documents.md) |

A tab's behaviour in full: [features](interaction/features.md).

## Where state lives

| What | Where | In git |
|---|---|---|
| Cross-surface settings (log level, tailnet host, webapp ports, server) | `config/config.json` | no, created from `config/config.sample.json` |
| UI preferences, folders, GitLab group, tokens, the Documents list | `config/webapp_config.json` | no, created from its sample |
| Registries | `config/apps.json`, `config/jobs.json` | no, created from the samples |
| Sign-in password hash, enrolled passkeys | `config/app_password.json`, `config/webauthn_devices.json` | no |
| Optional GitLab token | `.env` (`GITLAB_TOKEN`) | no |
| HTTPS certificate and key | `webapp/certificates/` | no |
| Session transcripts, job runs, the chief's files, outbox | under `webapp/` | no |
| Session status, written by the Copilot hooks | `~/.copilot/app-launcher-lite-state/` | outside the checkout |
| Job index and usage databases | a folder named for this app under the runtime data root (`APP_LAUNCHER_LITE_DATA_DIR` overrides it) | outside the checkout |

Every file the app writes while it runs is ignored by git or lives outside the checkout, so an update never conflicts. What a migration carries over: [install, update and migrate](install.md#migrate). The settings keys: [config](setup/config.md).

## Restart matrix

| You changed | Restart | Notes |
|---|---|---|
| webapp code, static assets, `config/config.json` | `tray.bat --restart` | keeps the session host's sessions |
| a file the session host imports | the operator restart of the session host | ends every live terminal, so never as a side effect |
| `requirements.txt` | `setup.bat`, then `tray.bat --restart` | |
| the Copilot hooks or skills | `copilot\install.py`, then a new Copilot session | hook configs load at CLI startup only |

The reasoning and the shell form that proves the new build is live: [restart and liveness](sessions/restart-and-liveness.md).

## Checks

- Is it up: the tray menu's **Open launcher**, or `GET /api/version`.
- Is it the right build: compare `git_sha` to `git rev-parse HEAD`.
- Are the Board's inputs there: `~/.copilot/app-launcher-lite-state/sessions-state.json` appears after a Copilot session runs, and Settings › GitLab tests the connection.
- Why the page misbehaves: [run troubleshooting](jobs/run-troubleshooting.md).
- What the gate runs before a change ships: [verification](performance/verification.md).

## Deeper reading

[Start here](start-here.md) for a first install · [architecture diagram](architecture.mmd) · [layout](layout.md) · [session view](sessions/session-view.md) · [interactive terminal](sessions/interactive-terminal.md) · [fresh-machine checklist](setup/fresh-machine-checklist.md).
