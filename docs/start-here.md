# Start here: install and first run

Install App Launcher Lite on another Windows computer and start it for the first time, step by step. Each step has the exact command, what success looks like and what to do when it fails. This page is the one list of steps; the reasons and the rest of the lifecycle (update, migrate, uninstall) are in [install, update and migrate](install.md), and how the pieces fit together is in the [quick reference](quick-reference.md).

Lite drives one coding agent, the GitHub Copilot CLI, and reads one forge, GitLab, through `glab`. Both need an account of the person's own, so their sign-ins are marked **You** below.

## For an agent

Asked to "install the launcher", read this page and follow it in order.

- Run the steps in a plain terminal, in the folder that will hold the clone, one at a time. Stop at the first step whose success check does not hold, and read that step's failure line before retrying; never repeat a failing command unchanged.
- Run `setup.bat -WhatIf` before `setup.bat`: it lists every change and makes none.
- Never delete, overwrite or reformat an existing `config/*.json`, the `.venv`, a `webapp/certificates/` folder or anything under `~/.copilot`. Setup never does, and neither should you. A computer that already has an install is not a first install: use the update or migrate section of [install, update and migrate](install.md).
- Steps marked **You** need the person at the keyboard: a sign-in, a password they choose, a value from their GitLab account, a certificate switch in an admin console, a passkey. Say what is needed and wait; do not bypass it, never invent a password or a token, and never read or print one.
- A result you could not observe is `unknown`, not a pass. Say so, with the command you could not run.
- Report each step with the proof its success check names, and list the **You** steps that are still open at the end.

## Steps

### 1. Check the prerequisites

```powershell
git --version
py -3 --version
```

Success: `git` prints a version, and Python prints 3.11 or newer (`python --version` serves when there is no `py` launcher).

If it fails: install Git for Windows and Python 3.12 first, then open a new terminal so `PATH` is current:

```powershell
winget install -e --id Git.Git
winget install -e --id Python.Python.3.12
```

Node.js and Tailscale are optional; later steps say what each unlocks.

### 2. Install the Copilot CLI and `glab`

```powershell
winget install -e --id GitHub.Copilot
winget install -e --id GLab.GLab
copilot --version
glab --version
```

Open a new terminal afterwards. Success: both `--version` commands print a version.

If it fails: [installing the agent CLIs](installing-agent-clis.md) lists the other install channels. Without `copilot` the Coding tab's launch button stays disabled; without `glab` the Board has no GitLab data.

### 3. Sign in to Copilot and GitLab (**You**)

```powershell
copilot
glab auth login --hostname <GitLab host>
```

At the `copilot` prompt the person types `/login` and finishes the browser sign-in (it needs an active GitHub Copilot subscription), then leaves the session. `glab auth login` asks for the same on GitLab. `<GitLab host>` is the person's own instance, `gitlab.com` for the hosted one.

Success: `glab auth status --hostname <GitLab host>` exits 0 and prints `Logged in to`. Copilot has no status command, so its sign-in is confirmed by the first session in step 9; until then it is `unknown`.

If it fails: re-run the sign-in; nothing is half-written. A person who prefers a personal access token follows [the GitLab sign-in](gitlab.md#sign-in) instead.

### 4. Clone the repository

```powershell
git clone https://github.com/ferraroroberto/app-launcher-lite.git
cd app-launcher-lite
```

Success: the current folder holds `setup.bat` and `tray.bat`.

If it fails: a clone that stops on authentication is a network or account problem, not a step to skip. The repository is public, so no sign-in is needed.

### 5. Preview setup

```powershell
.\setup.bat -WhatIf
```

Success: it lists the changes it would make (create `.venv`, install `requirements.txt`, create each config from its sample) and exits 0, with nothing created.

If it fails: the message names the cause. A Python older than 3.11 is the usual one; go back to step 1.

### 6. Run setup

```powershell
.\setup.bat
```

When it offers the Copilot hooks and skills, answer `n`: step 8 installs them with their checklist.

Success: the output ends with `Setup complete` and the exit code is 0. It then lists the required items, each `ok`, and the optional features, each `available`, `off` or `unknown`. An optional feature that is `off` is not a failure.

If it fails: a required item reads `missing` or `unknown`, and the line says what to install or fix. Fix it and run `.\setup.bat` again; running it twice is safe and the second run reports `unchanged`. A settings file that does not parse is left alone and reported, and the run exits 1: repair that file by hand.

### 7. Set the folders and the GitLab group (**You**)

`config/webapp_config.json` was created from its sample in step 6. Ask the person for these values and set them in that file, or in Settings once the tray is up:

- `projects_dir`: the folder whose child directories the Coding tab lists. Empty means the folder beside this checkout ([config](config.md)).
- `gitlab_group`: the GitLab group the Board reads, subgroups included, and `gitlab_host` when the instance is self-hosted.
- `copilot_models`: trim it to the ids the person's account offers; set `copilot_model` to `""` (auto) when none is known.

`config/apps.json` and `config/jobs.json` start as sample rows with placeholder paths. Keep the rows the person recognises and delete the rest; the Apps and Jobs tabs also edit them.

Success: `.\.venv\Scripts\python.exe -c "import json; [json.load(open(f'config/{n}.json')) for n in ('config','webapp_config','apps','jobs')]; print('config parses')"` prints `config parses`.

If it fails: the traceback names the file and line that does not parse; fix that file, never replace it with the sample.

### 8. Install the Copilot hooks and skills

```powershell
.\.venv\Scripts\python.exe copilot\install.py --what-if
.\.venv\Scripts\python.exe copilot\install.py
```

It writes only under `~/.copilot` (or `$COPILOT_HOME` when set): the hooks that feed the Board and the issue skills its Start buttons use. Success: the second run prints `[ok]` for each hook config and skill link, and its checklist reads `[ok]` for `Copilot CLI`, `glab signed in`, `git reaches GitLab without a prompt` and `venv`. A `[missing]` line says what to fix. A `[unknown]` line is not a pass: `git access ... not confirmed` means no https GitLab remote was found to ask, and `session-host not reachable` is expected until step 9.

If it fails: [the Copilot install](../copilot/docs/install.md) explains each line, including a computer whose skills live in a repo of its own. Restart any open Copilot session afterwards, since hook configs load at CLI startup only.

### 9. Start the launcher

```powershell
.\tray.bat
.\.venv\Scripts\python.exe -m src.launching.restart_check owner
```

`tray.bat` starts the tray icon, the webapp and the session host; it does nothing when a tray from this checkout is already running. Success: `restart_check owner` exits 0, which means this checkout is the one answering on the webapp port (`webapp.port` in `config/config.json`, 8465 by default), and `GET /api/version` reports `session_host.reachable` as `true`.

If it fails: `owner` exits non-zero when nothing answers yet (wait a few seconds and run it again, up to a minute) or when another checkout of the launcher holds the port. In the second case stop and tell the person; do not kill the other process. Use `.\scripts\webapp.bat` instead of `tray.bat` to run the webapp alone in a console and read its output.

### 10. Open it

Use the tray icon's menu: **Open launcher** opens the local address in the default browser.

Success: the five tabs (Coding, Apps, Jobs, Team OS, Board) draw, and the Settings gear opens Settings.

If a tab is empty: Coding lists `projects_dir`, and the Board needs the group from step 7 and a valid `glab` sign-in.

### 11. Optional: one session and one lane (**You**)

On the Coding tab, launch a Copilot session in a small project: it is the first proof that the Copilot sign-in from step 3 holds. To prove a lane end to end, tap **Start** on a small Backlog issue of a project under `projects_dir`. [The fresh-machine checklist](fresh-machine-checklist.md) has a proof for each of these, and says which parts have been proven live and which are `unknown`.

### 12. Optional: reach it from a phone (**You**)

Each of these needs the person, an account or a device of theirs:

1. **HTTPS certificate.** Tailscale installed and signed in on the computer and the phone, **DNS → HTTPS Certificates** switched on in the Tailscale admin console, then `.\.venv\Scripts\python.exe scripts\gen_tailscale_cert.py`. Success: `webapp\certificates\cert.pem` and `key.pem` exist; restart with `.\tray.bat --restart` and the address becomes `https://<host>.<tailnet>.ts.net:8465`. Without Tailscale, Settings › Connections can create a self-signed pair.
2. **Sign-in password.** `.\.venv\Scripts\python.exe -m src.password set` prompts twice for a password the person chooses. Until then a phone cannot swap a password for the token.
3. **Add to the home screen.** Open the address from the tray menu's **Copy Tailscale URL** in the phone's browser and use Share → Add to Home Screen.
4. **Passkeys.** The live terminal and the Documents text are passkey-gated. Enrol one from the tray menu's **Enroll device (5 min)** on the device that will use it; only the person can complete the prompt.
5. **Start at log on.** `.\setup.bat -Startup`, or the switch in Settings.

## After the first run

- Update later with `git pull --ff-only`, `.\setup.bat`, then `.\tray.bat --restart`: see [install, update and migrate](install.md#update).
- Moving to another computer or reinstalling in place: [migrate](install.md#migrate).
- Coming from the old two-repo install: [migrating from fleet-config-lite](migrating-from-fleet-config-lite.md).
- Something misbehaves: [run troubleshooting](run-troubleshooting.md).
