# Start here: install and run App Launcher Lite

This page takes App Launcher Lite from a fresh clone to a running launcher on another Windows computer, one step at a time. Each step has a command, a check that it worked, and what to do if it did not. How the app works once it runs: [quick-reference.md](quick-reference.md). Updating, moving to another computer and uninstalling: [install.md](install.md).

Lite drives one coding agent, the GitHub Copilot CLI, and reads one forge, GitLab, through `glab`. Both need an account of the person's own, so their steps are marked **human**.

## 1. Check the prerequisites

You need Windows 10 or 11, `git` and Python 3.11 or newer. Node.js and Tailscale are optional; later steps say what each unlocks.

```powershell
git --version
py -3 --version
```

- **Check:** `git` prints a version and Python prints 3.11 or newer (`python --version` serves when there is no `py` launcher).
- **If it fails:** install the missing tool, open a new terminal so `PATH` is current and run the check again:

  ```powershell
  winget install -e --id Git.Git
  winget install -e --id Python.Python.3.12
  ```

## 2. Install the Copilot CLI and `glab`

```powershell
winget install -e --id GitHub.Copilot
winget install -e --id GLab.GLab
copilot --version
glab --version
```

Open a new terminal afterwards.

- **Check:** both `--version` commands print a version.
- **If it fails:** [installing the agent CLIs](setup/installing-agent-clis.md) lists the other install channels. Without `copilot` the Coding tab's launch button stays disabled; without `glab` the Board has no GitLab data.

## 3. Sign in to Copilot and GitLab (human)

```powershell
copilot
glab auth login --hostname <GitLab host>
```

At the `copilot` prompt the person types `/login` and finishes the browser sign-in (it needs an active GitHub Copilot subscription), then leaves the session. `glab auth login` asks for the same on GitLab. `<GitLab host>` is the person's own instance, `gitlab.com` for the hosted one.

- **Check:** `glab auth status --hostname <GitLab host>` exits 0 and prints `Logged in to`. Copilot has no status command, so its sign-in is confirmed by the first session in step 10; until then it is `unknown`.
- **If it fails:** run the sign-in again; nothing is half-written. A person who prefers a personal access token follows [the GitLab sign-in](setup/gitlab.md#sign-in) instead.

## 4. Clone the repository

```powershell
git clone https://github.com/ferraroroberto/app-launcher-lite.git
cd app-launcher-lite
```

- **Check:** the current folder holds `setup.bat` and `tray.bat`.
- **If it fails:** the repository is public, so a clone that stops on authentication is a network or account problem, not a step to skip.

## 5. Preview setup

```powershell
.\setup.bat -WhatIf
```

- **Check:** it lists the changes it would make (create `.venv`, install `requirements.txt`, create each config from its sample) and exits 0, with nothing created.
- **If it fails:** the message names the cause. A Python older than 3.11 is the usual one; go back to step 1.

## 6. Run setup

```powershell
.\setup.bat
```

When it offers the Copilot hooks and skills, answer `n`: step 9 installs them with their checklist.

- **Check:** the output ends with `Setup complete` and the exit code is 0. It then lists the required items, each `ok`, and the optional features, each `available`, `off` or `unknown`. An optional feature that is `off` is not a failure.
- **If it fails:** a required item reads `missing` or `unknown`, and the line says what to install or fix. Fix it and run `.\setup.bat` again; running it twice is safe and the second run reports `unchanged`. A settings file that does not parse is left alone and reported, and the run exits 1: repair that file by hand.

## 7. Set the folders and the GitLab group (human)

`config/webapp_config.json` was created from its sample in step 6. Ask the person for these values and set them in that file, or in Settings once the launcher is up:

- `projects_dir`: the folder whose child directories the Coding tab lists. Empty means the folder beside this checkout ([config](setup/config.md)).
- `gitlab_group`: the GitLab group the Board reads, subgroups included, and `gitlab_host` when the instance is self-hosted.
- `copilot_models`: trim it to the ids the person's account offers; set `copilot_model` to `""` (auto) when none is known.

`config/apps.json` and `config/jobs.json` start as sample rows with placeholder paths. Keep the rows the person recognises and delete the rest; the Apps and Jobs tabs also edit them.

- **Check:** `.\.venv\Scripts\python.exe -c "import json; [json.load(open(f'config/{n}.json')) for n in ('config','webapp_config','apps','jobs')]; print('config parses')"` prints `config parses`.
- **If it fails:** the traceback names the file and line that does not parse; fix that file, never replace it with the sample.

## 8. Optional secret: a GitLab token (human)

Skip this step when `glab auth login` in step 3 was used. The only `.env` key is `GITLAB_TOKEN`, a personal access token the person creates in their GitLab account and types themselves ([the GitLab sign-in](setup/gitlab.md#sign-in) says where it goes).

- **Check:** the key name is present in `.env`; never print its value.
- **If it fails:** Settings › GitLab tests the connection and reports what is missing.

## 9. Install the Copilot hooks and skills

```powershell
.\.venv\Scripts\python.exe copilot\install.py --what-if
.\.venv\Scripts\python.exe copilot\install.py
```

It writes only under `~/.copilot` (or `$COPILOT_HOME` when set): the hooks that feed the Board and the issue skills its Start buttons use.

- **Check:** the second run prints `[ok]` for each hook config and skill link, and its checklist reads `[ok]` for `Copilot CLI`, `glab signed in`, `git reaches GitLab without a prompt` and `venv`. A `[missing]` line says what to fix. A `[unknown]` line is not a pass: `git access ... not confirmed` means no https GitLab remote was found to ask, and `session-host not reachable` is expected until step 10.
- **If it fails:** [the Copilot install](../copilot/docs/install.md) explains each line, including a computer whose skills live in a repo of its own. Restart any open Copilot session afterwards, since hook configs load at CLI startup only.

## 10. Start the launcher

```powershell
.\tray.bat
git rev-parse --short HEAD
curl.exe -s http://127.0.0.1:8465/api/version
```

`tray.bat` starts the tray icon, the webapp and the session host; it does nothing when a tray from this checkout is already running. The port is `webapp.port` in `config/config.json` (8465 by default), and the address is `https://` once a certificate pair exists in `webapp/certificates/`.

- **Check:** the JSON's `git_sha` equals the short hash `git rev-parse` printed and `session_host.reachable` is `true`. Then use the tray icon's menu: **Open launcher** opens the address in the default browser, and the five tabs (Coding, Apps, Jobs, Team OS, Board) draw, with the Settings gear opening Settings. A tab that stays empty is a missing setting: Coding lists `projects_dir`, and the Board needs the group from step 7 and a valid `glab` sign-in.
- **If it fails:** nothing answering yet means wait a few seconds and ask again, for up to a minute. Still nothing, or a `git_sha` that differs: another checkout of the launcher may hold the port. Stop and tell the person; never kill the other process. Run `.\scripts\webapp.bat` instead of `tray.bat` to run the webapp alone in a console and read its output ([run troubleshooting](jobs/run-troubleshooting.md)).

## 11. Optional: one session and one lane (human)

On the Coding tab, launch a Copilot session in a small project. To prove a lane end to end, tap **Start** on a small Backlog issue of a project under `projects_dir`.

- **Check:** the session opens and answers, which is the first proof that the Copilot sign-in from step 3 holds. [The fresh-machine checklist](setup/fresh-machine-checklist.md) has a proof for each of these, and says which parts have been proven live and which are `unknown`.
- **If it fails:** the Coding tab's launch button is disabled until `copilot` resolves on `PATH` (step 2); a refused lane start names the missing skill (step 9).

## 12. Optional: HTTPS and phone access (human)

Each of these needs the person, an account or a device of theirs:

1. **HTTPS certificate.** Tailscale installed and signed in on the computer and the phone, **DNS → HTTPS Certificates** switched on in the Tailscale admin console, then `.\.venv\Scripts\python.exe scripts\gen_tailscale_cert.py`. Restart with `.\tray.bat --restart`; the address becomes `https://<host>.<tailnet>.ts.net:8465`. Without Tailscale, Settings › Connections can create a self-signed pair.
2. **Sign-in password.** `.\.venv\Scripts\python.exe -m src.password set` prompts twice for a password the person chooses; Settings › Security › Password sets the same one in the app. Until then a phone cannot swap a password for the token.
3. **Add to the home screen.** Open the address from the tray menu's **Copy Tailscale URL** in the phone's browser and use Share → Add to Home Screen.
4. **Passkeys.** The live terminal and the Documents text are passkey-gated. Enrol one from the tray menu's **Enroll device (5 min)** on the device that will use it; only the person can complete the prompt.
5. **Start at log on.** `.\setup.bat -Startup`, or the switch in Settings.

- **Check:** `webapp\certificates\cert.pem` and `key.pem` exist, and the phone opens the HTTPS address without a certificate warning.
- **If it fails:** a missing pair means the Tailscale HTTPS switch is off or the command was not run from the checkout; an untrusted certificate on the phone means the self-signed pair is in use, so use the Tailscale one.

## Next

- Update later with `git pull --ff-only`, `.\setup.bat`, then `.\tray.bat --restart`: see [install, update and migrate](install.md#update).
- Moving to another computer or reinstalling in place: [migrate](install.md#migrate).
- Coming from the old two-repo install: [migrating from fleet-config-lite](setup/migrating-from-fleet-config-lite.md).
- Something misbehaves: [run troubleshooting](jobs/run-troubleshooting.md).
- How the pieces fit together: [quick-reference.md](quick-reference.md).

## For an agent

Asked to "install the launcher", work the steps in order in a plain terminal, in the folder that will hold the clone, and run each step's check before the next one. Stop at the first step whose check does not hold and read its failure line before retrying; never repeat a failing command unchanged.

- Run `setup.bat -WhatIf` before `setup.bat`: it lists every change and makes none.
- Stop and ask the person at every step marked **human**: step 3 (the Copilot and GitLab sign-ins), step 7 (their folders and GitLab group), step 8 (a GitLab token), step 11 (a first session and lane) and step 12 (the Tailscale switch, a sign-in password they choose, the phone, a passkey). Say what is needed and wait; never invent a password or a token, never read or print one, and never write a value into `.env` the person has not given.
- Never delete, overwrite or reformat an existing `config/*.json`, the `.venv`, a `webapp/certificates/` folder or anything under `~/.copilot`. Setup never does, and neither should you. A computer that already has an install is not a first install: use the update or migrate section of [install, update and migrate](install.md). Never delete a file to get past a failed step.
- A result you could not observe is `unknown`, not a pass. Say so, with the command you could not run.
- Report each step with the proof its check names, and list the **human** steps that are still open at the end.
