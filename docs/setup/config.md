# Config

The only `.env` setting is the optional `GITLAB_TOKEN` ([GitLab sign-in](gitlab.md#sign-in)). Every real config file is gitignored and has a committed `*.sample.json` template next to it in `config/`; copy a sample to its real name to start from it. Missing keys fall back to the defaults in code.

## `config/config.json`

Cross-surface settings read by the tray, the CLI and the server (defaults in `src/app_config.py`):

```json
{
  "log_level": "INFO",
  "tailnet_host": "pc.example-tailnet.ts.net",
  "webapp": { "enabled": true, "host": "0.0.0.0", "port": 8465, "session_host_port": 8466 }
}
```

| Key | Default | Effect |
| --- | --- | --- |
| `log_level` | `INFO` | Root logging level. |
| `tailnet_host` | `""` | A hostname or IP this PC is reached on (a Tailscale MagicDNS name, a VPN DNS name, a static VPN or LAN IP). The last choice for the Apps tab's **Open** and **Copy URL** address, used only when neither the page's own host nor a private address is known and the name does not point away from this PC ([Apps](../interaction/features.md#apps)), and one of the names a self-signed certificate is made for. It can stay empty. |
| `fleet_owner` | `""` | The GitHub account that owns your fleet repos, read by the Copilot helpers' fleet-repo check (`copilot/skills/_lib/fleet_core/fleet_repo_scan.py`). Empty makes that check stop with a message instead of guessing an owner. |
| `repo_aliases` | `{}` | Short names the owner-check back-fill accepts in an audit list, added to the built-in `al`, `hub` and `lite`: with `{"web": "example-web-app"}`, the short name `web` in front of an issue number reads as `example-web-app`. |
| `task_namespace` | `AppLauncherLite` | Task Scheduler folder the Jobs tab registers entries under (`\<name>\<job id>`): one name of letters, digits, `_`, `.` or `-`, read at startup. |
| `webapp` | `{}` | Embed section for the tray-spawned webapp: `enabled` (default true), `host`, `port` (default `8465`). **`webapp.port` is the one place the webapp port is set** — the tray, `scripts/launcher.py webapp`, `scripts/webapp.bat`, `tray.bat`'s restart reclaim, the PC mirror window URL and `GET /api/config` all read it (the `.bat` files through `python -m scripts.webapp_port`). A machine that serves on another port carries `"webapp": { "port": <n> }`; without the key every reader falls back to `8465`. `webapp.session_host_port` (default `8466`, must differ from `port`) is the same for the loopback session-host: the webapp, the tray, `restart-session-host.ps1` and the session-host spawn read it, and the tray's single-instance mutex is `Global\app-launcher-lite-<webapp port>-tray`. |

The `webapp` section also takes three tuning knobs whose defaults are almost always right: `startup_timeout_seconds` (`15.0`, how long the tray waits for the webapp to answer before declaring the boot failed), `request_timeout_seconds` (`1.0`, per health-probe timeout) and `poll_interval_seconds` (`0.4`, gap between probes). `server` (`"hypercorn"`) picks the server `app.webapp.serve` runs: `"hypercorn"` speaks HTTP/2 to browsers over TLS and HTTP/1.1 to clients that offer only that; `"uvicorn"` is the HTTP/1.1-only fallback. Any other value stops the tray at boot with an error naming the key; a change takes effect on `tray.bat --restart`.

## `config/webapp_config.json`

UI preferences and secrets, written by the web UI's **Save**. The field list lives in `src/webapp_config.py` (dataclass and serializer); the sample file and this page track it.

The file may carry a byte-order mark, which some Windows editors write. A file that cannot be read as a JSON object, such as one with a syntax error, is never written over: the app logs a warning, a save is refused with the reason and the file stays as it was. Until it is fixed or moved away, the app does not use what is in it. A file that reads fine but holds an unusable `session_retention_days` changes nothing else: the log and the settings file banner name the key, and only the sweep is off.

### Network

| Key | Default | Effect |
| --- | --- | --- |
| `host` | `0.0.0.0` | Webapp bind address. The webapp *port* is `config.json`'s `webapp.port`; a leftover `port` key in an older file is ignored, except in a linked git worktree, where the `port` that worktree setup writes here wins so a worktree webapp never binds the primary's port. A leftover `session_host_port` is ignored too: `webapp.session_host_port` sets it. |
| `serve_over` | `auto` | How the webapp is served, applied at the next restart (Settings > Connections > **Serve over**): `auto` is HTTPS when `webapp/certificates/` holds `cert.pem` and `key.pem`, else HTTP; `https` serves HTTPS (HTTP until a certificate exists); `http` never uses TLS; `both` adds plain HTTP on `serve_http_port` beside HTTPS. See [Remote access](../../README.md#remote-access--tailscale-or-any-vpn). |
| `serve_http_port` | `8475` | The plain-HTTP port `both` adds; with `both` it must differ from the webapp and session-host ports. If another program holds it, the start logs a warning and serves HTTPS only. |

### Coding, Apps and Team OS

| Key | Default | Effect |
| --- | --- | --- |
| `projects_dir` | the fleet root ([docs/machine/fleet-paths.md](../machine/fleet-paths.md)), else the parent of this repo | Folder whose direct child directories the Coding tab lists. |
| `projects_ignore` | `[]` | Case-insensitive folder-name globs (`*`, `?`) hidden from the Coding tab; VCS and build directories are always skipped. |
| `coding_favorites` | `[]` | Starred project ids, managed by the per-tile ★. |
| `coding_hidden_agents` | `[]` | Launch buttons hidden from project rows: agent ids (only `copilot` here) plus the pseudo-ids `vscode` (the whole project ⋮ menu) and `github`. A *hidden* list, so anything new appears by default. |
| `coding_favorite_agent` | `copilot` | The agent whose launch button stays on a project row. Only `copilot` exists here, and an unknown id is saved as the default. |
| `apps_scan_root` | same as `projects_dir` | Root the Apps-tab scan walks for launcher bats. Empty scans nothing; set it empty when another launcher install shares the PC. |
| `mini_apps_root` | `""` | Optional folder of small helper bats; a scan lists each `.bat` directly inside it in the Apps tab's **Mini apps** group, autostart off. Empty hides the group. Read on the next webapp start. |
| `team_os_dir` | `team-os` under the fleet root, else sibling `../team-os` | The **engine root**: the folder every Team OS session starts in, and the one place the tab reads. Its skills sit at `.github/skills` (`.claude/skills` is read too, and `.github` wins on a duplicate name); `identity/` may be a symlink or junction into a skill pack, and the tab reads the pack's files through the link; a skill folder that is a link is never listed (the shared skill scan skips it), so add the pack's checkout as a skill source instead. A path that names anything else outside the engine is refused. When neither skills directory exists the tab shows disabled. **Not a field of `POST /api/config`** (that answers 400): Settings > Folders saves it through `POST /api/settings/team-os-root`, which only the PC itself, or a tailnet client holding a passkey token, may call, and which accepts only a folder strictly inside the fleet root or this repo's parent (judged by where it resolves, so a link cannot lead out). A root elsewhere is approved by naming its parent in the `TEAM_OS_APPROVED_ROOTS` environment variable (folders joined by `;` on Windows) when the app starts; no request or config write can add one. |
| `skill_sources` | `[]` | The skill sources the Team OS tab lists, each `{id, label, skills_dir, cwd}`: `skills_dir` is a checkout whose `.github/skills` (and `.claude/skills`) hold the skills, read the way `team_os_dir` is; `cwd` is the folder its sessions start in. Empty means one source `team-os` made in memory from `team_os_dir` for both folders, so an install that never sets it is unchanged and its file is never rewritten; a saved list replaces that source, and the first source in it is the one the weekly recap reads and launches in. At most 8; ids are lowercase letters, digits, `-` and `_`. Written by Settings > Folders > Skill sources, which refuses a folder that does not exist. |
| `team_os_favorites` | `[]` | Skill keys pinned to the top of the Team OS list: a skill's folder name for the first source, `<source id>/<folder name>` for any other, so two sources with a skill of one name pin apart. Written by the pin star; not edited by hand. |
| `team_os_conversation_pins` | `[]` | Conversations pinned to the top of a skill's history, as `<skill key>/<capture file>`, with the skill keys of `team_os_favorites`. Written by Pin in a conversation's menu or a swipe left; a rename from the app keeps the pin. |
| `fleet_config_dir` | this repo's `copilot/` | Folder with the Copilot hooks, chief helpers and chief skill. The chief runs in it; the Board, the active-issue claims and the owner checks load their helpers from it. Empty means the default, and a path wins, so a machine that still holds the old fleet-config-lite path must repoint it: `copilot/install.ps1 -Migrate` offers to ([migration](migrating-from-fleet-config-lite.md)). |

### Board and GitLab

| Key | Default | Effect |
| --- | --- | --- |
| `sessions_state_file` | `~/.copilot/app-launcher-lite-state/sessions-state.json` | Session-status file written by the Copilot hooks in `copilot/hooks/`. Absent, corrupt or stale degrades to an `unknown` status, never an error. |
| `gitlab_group` | `""` | GitLab group (subgroups included) the Board's `glab` queries span; a personal (user) namespace is not a group and is refused. Empty keeps the panel dormant with a Settings hint. |
| `mirror_term_list_path` | `""` | Where the Team mirrors privacy scan reads its term list (Settings > Folders). Empty uses the default lookup; see [team-mirror.md](team-mirror.md#the-term-list). |
| `team_mirror_test_project` | `""` | The full URL of the one private GitLab project the Team Mirror live check may write to. Empty, the check refuses to run; see [team-mirror.md](team-mirror.md#live-check). |
| `release_checkout` | `""` (detected) | Full path of the checkout the fleet packages are released from. With `release_second_remote` it turns on the Packages card's **Releases on** section; see [package-sync.md](../jobs/package-sync.md#a-second-git-host). |
| `release_source_remote` | `origin` | That checkout's git remote where the releases are made. |
| `release_second_remote` | `""` (detected) | That checkout's git remote that gets a copy of each release's tag and files. One setting for every package of that source; empty values are detected. Settings > Folders changes all three. |
| `gitlab_host` | `""` | Self-hosted GitLab instance, passed to every `glab` call (the Board's and the chief's) as `GITLAB_HOST`. Empty takes the host of the checkout's `origin` when that is not GitHub, else gitlab.com. |
| `gitlab_token_location` | `""` | Where glab's token comes from: a glab config folder or `config.yml`, or a file holding only the token. Only the path is stored. Empty uses glab's own sign-in, then `GITLAB_TOKEN` in `.env`; see [gitlab.md](gitlab.md#sign-in). |

What is verified live against GitLab is listed in [GitLab](gitlab.md#verified-live-and-not).

### Machine health

| Key | Default | Effect |
| --- | --- | --- |
| `llm_hub_url` | `""` | Base URL of the local hub; empty [looks it up](#hub-address). The PC load sheet's Health row and its ports, commit, memory-user and disk rows come from `GET <base>/admin/api/machines/health`, read by a background sampler once per 30 s with a 3 s limit, only while a page is open and visible, or while a cleared alert's condition is still over its limit. No hub known reads `Not confirmed` with the reason. Set in Settings > Local hub (a blank address goes back to the lookup, **Use the local hub** saves the detected address), or in the file. A saved address takes effect at once, with no restart. Settings accepts only `http` or `https` on this PC or a private-network address with no path, and saves it only when `<base>/healthz` answers; a refusal names the reason and keeps the saved value. Job failure summaries (`notify_failure_summary`), the proof judge, the Team Mirror PR text and dictation with no `speech_base_url` use the same hub. |
| `llm_model` | `""` | Chat model the hub's text features send (job failure summaries, Team Mirror PR text), in the file only. Empty picks one from the hub's `GET /v1/models` (cached 60 s, speech-only models left out): `claude-haiku-4-5` when it is served, else the first chat model listed. A model the hub does not serve, or none served, skips the call with one warning naming the feature; the failure push goes out without its summary and the Team Mirror PR text falls back to the commit subjects. A hub whose list cannot be read gets the call as before. The proof judge needs an image-reading model: it sends `claude_sonnet` only when the hub serves it, else it uses Copilot. Every hub call carries `X-Client-Id: app-launcher-lite/<feature>` (`failure-summary`, `team-mirror`, `proof-judge`), and a 400 or 404 from the hub is logged once per feature with its reason. |

### Copilot launch settings

`src/launching/flags.py::build_copilot_flags` turns these into the `copilot` argv. Semantics verified on Copilot CLI 1.0.70:

| Key | Default | Effect |
| --- | --- | --- |
| `copilot_models` | `["gpt-6-luna", "gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol", "mai-code-2-flash", "claude-sonnet-5.6"]` | Model ids the pickers offer. Edited here or in Settings > Agents > GitHub Copilot. A saved list replaces this default, so Settings offers an Add button for any default id the saved list lacks. **Explicit ids are tenant-gated**: which ids an account may use depends on its plan, so edit the list per install; in a launcher session Copilot falls back to its own pick and prints one line when an id is unavailable. |
| `board_dispatch_model` | `""` | The Board's **Start with** pick, saved when picked: `copilot:<id>` for an id in `copilot_models`, or `""` for none saved (a Board start then takes `copilot_model`). Any other value is a 400 on save; on load, a pick the model list no longer offers falls back to `""` with a warning. |
| `copilot_model` | `mai-code-2-flash` | Saved `--model`. For a launcher session, `""` or `"default"` means let Copilot pick (auto) and omits the flag. A headless run (the proof judge on Copilot, the chief's handover distill, the capability probe's live runs) always passes `--model`: the one asked for, else this value, else `mai-code-2-flash` (`src/launching/headless_model.py`). Lite never retries such a run on another model and reports Copilot's own message when it fails; what the CLI does there with an id the plan does not offer is `unknown`. |
| `copilot_effort` | `xhigh` | `--effort` (`""`, `none` … `max`; `""` omits it). Emitted **only alongside an explicit model**: the auto model rejects it, so an empty or default model drops both flags. |
| `copilot_context` | `long_context` | `--context` for `default` or `long_context`; `""` omits it. |
| `copilot_autopilot` | `true` | Adds `--autopilot`. |
| `copilot_skip_permissions` | `false` | Opt-in `--allow-all` (every tool permission). |
| `copilot_remote_session` | `true` | Remote access for every Copilot session Lite launches (Coding, Board and chief, Team OS), shown in Settings as **Remote session**. Copilot has no launch flag for it: it is the user settings `ahpEnvironment.acceptRemoteConnections` and `ahpEnvironment.publishNewSessionsByDefault`, which Lite sets together before each Copilot launch (`copilot config`, skipped when they already match). `false` sets both off, so a new session starts unshared. Those two settings live in `~/.copilot/settings.json` (or `$COPILOT_HOME`) and are shared by every Copilot session on the PC, including ones started outside Lite; a session reads them as it starts, so a running session keeps its state. Probed on CLI 1.0.114. |
| `copilot_web_url_prefix` | `""` | Override only. A full-control Copilot session's **Copy link** gives `https://<host>/copilot/tasks/<task id>`, where `<host>` is the host the Copilot CLI is signed in to, github.com or GitHub Enterprise (`lastLoggedInUser.host` in `~/.copilot/config.json`, or under `$COPILOT_HOME`). Set a full URL prefix, e.g. `https://ghe.example.com/copilot/tasks/`, only when the derived one is wrong; empty, or not an `http(s)` URL, keeps the derived one. See [session view](../sessions/session-view.md#copy-link). |
| `copilot_subagent_model` | `""` | Settings > Coding agent > **Sub-agents**: one model, from `copilot_models`, for every Copilot sub-agent, or `inherit` (shown as **Same as agent**), Copilot's own keyword for "the parent session's effective model" (`copilot help config`, CLI 1.0.129): Lite writes it as is, so each sub-agent follows its session's model, a Coding agent model change needs no rewrite, and `chief_ops.py dispatch` keeps each lane's asked model. Copilot picks a sub-agent's model from `subagents.agents.<name>.model` in its settings file, has no switch for all of them, and refuses that key in `copilot config` ("Edit settings.json directly"), so Lite writes the file itself on save and at start (canonical instance only), keeping every other key, replacing it atomically and keeping a `settings.json.bak` (`src/launching/copilot_subagents.py`). The sub-agents it lists: the built-ins in the newest CLI package (`%LOCALAPPDATA%/copilot/pkg/<platform>/<version>/definitions/*.agent.yaml`), personal agents in `~/.copilot/agents/`, the agents folders of each repo under `projects_dir` (.github/agents and .claude/agents), and any name the file already configures. Plugin agents are not listed (none installed to prove their layout on), and a repo's `.github/copilot/settings.json` or `settings.local.json` gets the same write only when it exists. A ledger in Lite's state folder (`subagent-model.json`) records what each write replaced, so `""` (shown as **Copilot's defaults**, Copilot's own per-agent choice, not the Coding agent's model) puts back only the keys Lite wrote and still holds. Settings shows how many sub-agents carry the model and names any file it could not write; with the CLI package not found the built-ins are `unknown` and only named ones are covered. While it is set, `chief_ops.py dispatch` runs every lane on it whatever `--model` asks and prints `MODEL_CLAMPED=`. Probed on CLI 1.0.129: with the session on `gpt-5.6-luna` the explore sub-agent ran on the model written here. |
| `launch_presets` | `[]` | Named Copilot launches: `{id, name, agent: "copilot", model, effort, context?}` rows (at most 12, unique names), written through `POST /api/config` (an `id` is assigned when absent) or from Settings › Coding agent › Launch presets, which adds, edits, renames and removes them; a refused write is a 400 whose body carries `field` (`name`, `model`, `effort`, `context`, or empty for the list) and the row `index`. `GET /api/config` gives the editor `copilot.preset_efforts` (each listed model's efforts) and `copilot.preset_contexts`. The Projects launch toolbar offers a dropdown with Default and one row per preset whose model is in `copilot_models`; a launch from a preset sends `--model`, `--effort` and, when the preset has a `context` (`default` or `long_context`), `--context`; without one the saved `copilot_context` applies. `effort` must be one the model offers: `mai-code-2-flash` takes `low`, `medium`, `high`, `xhigh` and `max`, `gpt-6-luna` takes `none` through `max` but not `minimal` (both probed), any other model takes any level the CLI accepts and the CLI decides. The launch route refuses a model outside `copilot_models`. |

The `.sample` file carries a `copilot_models` default list; a per-launch model (Team OS, Board) follows the same rules, and an empty or `default` override means no `--model` and no `--effort`.

### Usage card

| Key | Default | Effect |
| --- | --- | --- |
| `copilot_monthly_credits` | `300` | Settings > Coding agent > **Monthly allowance** (AI credits, 1–100000). A fallback only: the Code tab's Usage card takes the allowance from the Copilot plan as the CLI last cached it, and names this value when that cannot be read. |

### Chief

Settings > Chief, plus the chief's state files. The behaviour behind each switch is described in [The chief](../jobs/board.md#the-chief).

| Key | Default | Effect |
| --- | --- | --- |
| `chief_model` | `mai-code-2-flash` | The chief's Copilot model; the chief needs the helpers in `copilot/` ([README](../../README.md#status)). A value outside `copilot_models` shows as not offered in Settings > Chief, and a start uses Copilot's own pick and returns a `warning`. |
| `chief_context` | `""` | The chief's `--context` (`""`, `default`, `long_context`). `""` follows `copilot_context`, so an install that never sets it launches the chief as before. |
| `chief_effort` | `""` | The chief's `--effort` (`""`, `none` … `max`), with the same only-beside-an-explicit-model rule as `copilot_effort`. `""` follows `copilot_effort`. |
| `chief_lane_models` | `{}` | The model an auto-drained audit lane runs on, per tier: `{"easy": "<id>", "hard": "<id>"}`, each one of `copilot_models` or `default`. `perf-review` and `prompt-drift` audits are `hard`, every other kind `easy`. A tier left out, or naming an id not offered, runs with `default` (Copilot's own pick). Edited here, no Settings row. |
| `chief_worker_cap` | `3` | The most worker sessions the chief runs at once, 0–10. `0` is ad-hoc mode, for a machine with no planned batch: the chief starts no lane on its own (a lane you ask it for directly may run, one at a time), drains nothing, and neither the fallback wake nor its turn-end hold reports a free slot. A save that raises it writes one `cap-raised` mailbox event. The chief itself never counts. |
| `chief_worker_cap_scope` | `chief` | What the cap counts: `chief` only the sessions the chief started, `all` every live session. |
| `skills_dir` | `""` | Folder holding the `issue-add`, `issue-start`, `issue-yolo` and `issue-finish` skills a lane runs (Settings > Chief > **Skills folder**). Empty uses the ones bundled in the Copilot folder; a lane start is refused while one is missing. See [installing the Copilot side](../../copilot/docs/install.md). |
| `chief_doorbell` | `false` | Type one wake-up line into an idle chief whose mailbox holds events. |
| `chief_fallback_minutes` | `30` | Ring the idle chief once when mail has waited this long, a chief-managed lane has sat idle at a turn end this long with nothing newer from it, or worker slots sat free while a queued plan row could start; 0–1440, `0` off. Independent of the doorbell. |
| `chief_rering_seconds` | `60` | Wait before ringing again after a ring that did not land, 30–600. |
| `chief_unread_alert_minutes` | `15` | Unread mail this old moves the chief to Your turn, 5–240. |
| `chief_reoffer_minutes` | `15` | Claimed but unacknowledged mail is offered again after this long, 10–120. |
| `chief_hold_minutes` | `10` | The turn-end hook holds the chief at most once per this window, 5–60. |
| `chief_auto_drain` | `true` | Let the chief queue unattended audit fixes and start them when a worker slot frees. |
| `chief_ask_when_lane_free` | `false` | Settings > Chief > **Ask when a lane is free**. Off, the chief raises no idle-slot question and its turn end is not held for free slots (`slots-idle` prints `SLOTS_IDLE=off reason=ask-off`); queued, agreed work still drains. A missing or unreadable value is off. Served as `settings.chief_ask_when_lane_free`. |
| `chief_autopilot` | `"off"` | Close out finished chief lanes without a chief turn: `off`, `dry-run` (only journals what it would do) or `on`. Needs the `copilot/` folder installed ([rules](../../copilot/docs/chief.md#autopilot)). |
| `chief_trigger_label` | `false` | Queue trigger: lets the chief's drain queue an open, owner-authored issue that carries the label in `chief_trigger_label_name`. Served as `settings.trigger_label`. A trigger only adds a plan row, which names the trigger; auto-drain, the worker cap and the dispatch rails still decide when it starts. |
| `chief_trigger_label_name` | `"chief-queue"` | The label the label trigger looks for, 1 to 50 characters. Served as `settings.trigger_label_name`. |
| `chief_trigger_ci` | `false` | Queue trigger: one fix row per red streak of a project's default-branch pipeline that no red-main issue covers. Served as `settings.trigger_ci`. |
| `chief_trigger_schedule` | `false` | Queue trigger: each entry in `chief_trigger_schedules` queues its issue at its time. Served as `settings.trigger_schedule`. |
| `chief_trigger_schedules` | `[]` | Schedule entries, one line each: `daily` or a weekday (`mon` to `sun`), a 24-hour `HH:MM`, a `repo#N` issue and an optional brief path. A line that does not parse is refused on save. Stored as the lines; served parsed as `settings.trigger_schedules`, a list of `{every, at, ref, brief}`. All five save from Settings › Chief › Queue triggers through `POST /api/config`. |
| `chief_auto_compact_threshold` | `30` | Context-use percent at which the chief compacts itself, 10–90; `0` off. |
| `package_go_live` | `true` | A merged runtime package bump in a GitLab repo is pulled, installed and restarted on its own ([package-sync.md](../jobs/package-sync.md#going-live)). The Packages card has the switch. |
| `chief_job_failures` | `true` | Leave the chief a mailbox event when a Job run fails, fails before it starts (once per failure streak), goes quiet for half its no-output bound, or its script is missing, while a chief is live. |
| `chief_plan_file`, `chief_managed_file`, `chief_inbox_dir` | `chief-plan.json`, `chief-managed.json`, `chief-inbox` under `~/.copilot/app-launcher-lite-state/` | The chief's plan, the register of sessions it started and its mailbox folder. |

### Hub address

Every hub client asks `src/clients/hub_endpoint.py`, Lite's binding of the fleet's vendored resolver `src/hub_endpoint.py` (copied byte for byte from project-scaffolding, which documents its contract). Lite asks for the hub-lite (`local_llm_hub_lite`) with detection on. The first of these that answers wins:

1. the saved `llm_hub_url` (Settings > Local hub), never probed;
2. the `FLEET_LOCAL_LLM_HUB_LITE_URL` environment variable;
3. the `local_llm_hub_lite` key of `~/.fleet/endpoints.toml`, a machine file that is never committed;
4. detection: `127.0.0.1:8020` (hub-lite) and then `127.0.0.1:8000` are asked `/healthz`, and only `{"ok": true}` naming itself `local-llm-hub` or `local-llm-hub-lite` counts, so another service on one of those ports is not taken for the hub.

```toml
# ~/.fleet/endpoints.toml
local_llm_hub_lite = "http://127.0.0.1:8000"
```

A value that is set but wrong (not an `http` or `https` URL, a machine file that does not parse) is `unknown` with the reason and never falls through to a later step. So is detection that finds no hub; no address is assumed. Each probe has a 1 s limit and its result is kept for 30 s. The webapp looks once as it starts and then only when something asks; until that first look ends `GET /api/config` does not wait for it: it answers `unknown` with `llm_hub_pending: true`, and the page asks again 3 s later. Detection stays on this computer: a hub elsewhere on the private network has to be named in one of the first three. `FLEET_HUB_DETECT=off` stops detection, which the test suite sets, with a non-address in the variable, so a run never reaches a live hub. Settings > Local hub and the speech sheet name the source of an address nobody saved.

A hub-lite serves only its local models. The failure summary and the proof judge ask for a Claude model, which it refuses, so they fall back to the raw tail and to Copilot.

### Speech to text

Settings > Connections > **Speech to text**; the request and recording behaviour is in the [README](../../README.md#speech-to-text).

| Key | Default | Effect |
| --- | --- | --- |
| `email_enabled` | `false` | Settings > **Email**: lets the chief read the Inbox through [folder-explorer](https://github.com/ferraroroberto/folder-explorer)'s service API, the PC's one email owner. Off, nothing is probed. `GET /api/email/status` answers `{enabled, state, reason, base_url}`: `off`, `available`, `not-answering` or `not-set-up`. The address is `config.json` `webapp.folder_explorer_port` (default `8453`). |
| `speech_enabled` | `false` | Turns on the mic in every message box and answer field. Off, the mic is greyed and a tap says why. A page reads this when it loads; while its mics are off it reads it again when a message box opens and on a tap, so a switch turned on elsewhere, or a speech server that started later, needs no reload. |
| `speech_base_url` | `""` | Base `http(s)` URL of an OpenAI-shaped speech server; audio goes to `<base>/audio/transcriptions`. Empty uses `<hub>/v1` of the [looked-up hub](#hub-address), and `speech_api_key` is then not sent. A local hub here also streams dictation ([streamed dictation](#streamed-dictation)). |
| `speech_model` | `""` | Model name sent with each upload; omitted when empty. |
| `speech_api_key` | `""` | Bearer key sent when set. A secret, never returned by the API. |
| `speech_keep_recordings_hours` | `24` | Hours each dictation take stays on disk, 0–720; `0` keeps none. While the config file cannot be read the window is unknown and nothing is deleted. |

#### Streamed dictation

When `GET <endpoint>/audio/health` answers 200 with `status` `ok`, as the local LLM hub does, a take is streamed and its text appears while the owner speaks. No setting turns it on, and any other answer (a hosted endpoint, a server with no such route, no answer within 2 s) keeps the single upload per take. The verdict is cached per endpoint (5 minutes for a hub that streams, 30 seconds for a no) and a cache miss probes in the background while the session request waits at most 2 s, so a hub whose health answer is slower than that (the full hub takes about 4 s) gives one single-upload take and streams from the next. That wait never delays recording: the page records from the moment the microphone is granted and asks for the session behind it, holding the audio captured meanwhile (the vendored `_vendored/controls/recorder`) and sending it first once the session opens. A take stopped before its session opens goes up as one upload. Each take logs one `[dictation] timing from tap:` line in the browser console (mic, recording, first chunk, session), so a slow start names its step. A hub transcribes on this PC or the LAN at no cost per call, which is why it alone is streamed to.

The endpoint itself only transcribes whole files, so streaming needs no streaming model: an offline recognizer such as Parakeet or whisper serves it, with or without `speech_model`. The page sends the take to `POST /api/transcribe/sessions` and its `/chunk?seq=N` route as one-second runs of 16 kHz mono 16-bit PCM, so no container is decoded and no ffmpeg is needed. Whenever 0.8 s of new audio has arrived and no other partial for the take is running, the webapp sends everything heard so far, as WAV, to `<base>/audio/transcriptions`, and the text reaches the page over Server-Sent Events (`GET .../events`). `POST .../finish` transcribes the whole take once more, and that text is the one the box keeps. A retried chunk that had already landed is ignored by its sequence number. If a chunk was lost after its retries, or the finish failed, the page sends the whole take to `/api/transcribe` instead, so the kept text misses nothing. A take is capped at ten minutes, and one with no activity for two minutes is dropped (`src/speech/stream.py`).

### Auth and terminal

| Key | Default | Effect |
| --- | --- | --- |
| `auth_token` | `""` | Bearer token required from every caller but the PC itself. Empty refuses every other device: the gate fails closed. Generate with `scripts/gen_token.py`. |
| `auth_password` | `""` | Legacy plaintext sign-in password, checked only until Settings › Security › Password (or `python -m src.password set`) stores a salted hash in `config/app_password.json`; the hash then wins and this can be deleted. |
| `tailnet_allowlist` | `[]` | Extra IPs and CIDRs allowed on terminal routes beyond loopback and the Tailscale CGNAT range `100.64.0.0/10` — how a non-Tailscale VPN enables the terminal. |
| `terminal_allow_private_lan` | `false` | Trust the private network (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, link-local, IPv6 unique-local) on terminal routes, for a PC with no Tailscale whose phone joins over a trusted LAN. The bearer token and passkey still apply. Prefer `tailnet_allowlist` with one subnet when the LAN is shared. Settings › Terminal has the switch (**Allow private network without Tailscale**, with a warning before it turns on); it applies at once, with no restart, and can be changed only on the PC itself or over Tailscale. |
| `screen_allow_private_lan` | `false` | Also trust the private network for the screen view, which shows the whole desktop. Needs `terminal_allow_private_lan` on: with it off the screen view stays Tailscale-only, and turning the first switch off turns this one off. Settings › Terminal: **Also allow screen view without Tailscale**. |
| `webauthn_rp_id` / `webauthn_origin` | `""` | Passkey relying party: the bare hostname the phone browses to, and the full https origin. Both empty turns the passkey gate off. |
| `webauthn_rp_name` | `Launcher` | Display name in the passkey prompt. |
| `claude_show_local_window` | `true` | Allow the dedicated PC window at all, for a launch and for a row's **Open in new window**. (The key name predates the Copilot-only fork.) |
| `open_sessions_in_window` | `false` | Open every new launch's terminal in the dedicated PC window. Off, it renders in the page. Needs `claude_show_local_window`. |
| `prevent_lock` | `false` | Settings › This PC › Prevent lock. On, the canonical webapp moves the pointer 1 px every 15 s (up, then down) and holds a per-process keep-awake request, so the PC does not lock for being idle; it skips a beat after real input. Off, nothing runs and nothing is held. Saved through `POST /api/config`; see [`docs/machine/prevent-lock.md`](../machine/prevent-lock.md). |
| `mirror_browser` | `chrome` | The browser a session's PC window opens in: `chrome` or `edge` open a dedicated app window in that browser, found through App Paths and then Program Files, and fall back to the other one and then the Windows default when it is not installed; `system` opens the page in the Windows default browser. The window runs on its own browser profile folder under the app's runtime data, so a browser already open does not swallow the window's flags. Edited from Settings › Sessions › Window browser. |
| `photo_compression` | `light` | How far the composer shrinks an attached photo or screenshot over 600 KB before it uploads it: `off` (the original), `light` (up to 3072 px, JPEG q0.92, screenshots stay lossless PNG) or `standard` (up to 2048 px, JPEG q0.85). Settings › Photo compression, applied at the next attach. See [interactive terminal](../sessions/interactive-terminal.md). |
| `open_sessions_in_chat` | `true` | A session never opened before starts in Chat. Off, it starts in Terminal. |
| `desktop_browser` | `chrome` | Where a link tapped in Chat opens when the page runs on the PC itself: `chrome` (falls back to the Windows default) or `system`. |
| `terminal_history_lines` | `10000` | Scrollback the session-host replays on (re)connect, 200–50000. |
| `terminal_timing_log` | `false` | Diagnostics: logs each terminal keystroke's stage timings and any event-loop stall over 100 ms to `webapp/slow-requests.log`. Read live. Off, a stall of a second or more is still logged there, marked `(idle check)`. |
| `request_budgets` | `{}` | Per-request-class time budgets, `{class: [soft_s, hard_s]}`, laid over the defaults in [diagnostics](../jobs/diagnostics.md#request-timings-and-budgets). Read live. |
| `transcript_page_cache_size` | `32` | Parsed transcript pages kept for files that have not changed since, so reopening a chat does not parse it again; `0` turns the cache off. |
| `transcript_tail_cache_mb` | `32` | MB of session transcript tails kept for files that have not changed, so the session list and the Board open each transcript once per change instead of once per reader per poll; `0` turns the cache off. |
| `transcript_resolve_miss_ttl_s` | `10.0` | Seconds a Copilot session whose event log was not found answers "not found" before the session-state folder is scanned again. A new session folder ends the wait early. |
| `poll_board_s`, `poll_sessions_s`, `poll_transcript_s`, `poll_pause_hidden` | `5`, `5`, `3`, `true` | How often the Board, the session list and an open chat refresh, in seconds, and whether a hidden tab stops every page poll. Settings > Performance; applied live. |
| `pool_hot_poll`, `pool_session_reads`, `pool_input`, `pool_sends`, `pool_git_status` | `8`, `12`, `4`, `0`, `2` | Thread limits for the Board and session builds, transcript reads, message sends, every other route without its own pool (`0` picks from the CPU count), and the git scan (one thread runs one git process at a time, so this is also the most git processes alive during a scan). Settings > Performance; applied live. |
| `git_status_ttl_s` | `10` | Seconds a git scan is served as it is before the next poll refreshes it behind the response. |
| `request_budget_scale` | `1.0` | Multiplier on every request budget, so a slow PC logs fewer breaches. |
| `speech_streaming_enabled` | `true` | Live dictation streaming: a take goes up while it records and shows partial text. `false` (the Light machine value) sends the take whole at Stop, which is faster on a slow PC. Read at the start of each take. |
| `large_upload_max_mb` | `2048` | Limit for the composer's **Attach large file (not read)**, 1–10240 MB; the ordinary attach keeps its fixed 12 MB. |
| `outbox_scratch_roots` | `["%TEMP%/claude"]` | Folders, besides a session's own, an agent may send a file to Chat from. A Chat file chip may open a file from them too, and a folder chip opens its folder view ([session-view.md](../sessions/session-view.md#file-chips)). `%VAR%` and `~` expand; Settings › Folders validates each on save. |
| `outbox_allow_any_local_path` | `false` | Settings › Folders › **Open files anywhere on this computer**. On, every reader of the folders above (file chips, their Open and Download, the folder view, the session and Job outboxes) also takes any file on a local drive. Never opened while on: the fixed list in [session-view.md](../sessions/session-view.md#file-chips). Network and device paths stay refused. |
| `data_structure` | the app's two databases | Settings › Data structure: the databases shown, each `{id, label, file}` with `file` a bare name in Lite's runtime-data folder. A row that does not fit is dropped with a warning in the log ([Features](../interaction/features.md#settings)). |
| `documents` | `[]` | Files the reading sheet may show besides the built-in ones, each `{id, title, repo, path}`; a row with a built-in's id replaces it ([Documents](../interaction/documents.md)). |
| `session_retention_days` | `365` | A daily sweep deletes per-session logs and transcripts older than this; live sessions are never touched. `0` keeps everything; a missing key means 365. Only a whole number, 0 or more, is a window: any other value (`null`, a negative or fractional number, a quoted number, any other type) is a config error naming the key, and a save from Settings keeps it as written. While the value is unusable or the config file cannot be read, the window is unknown and nothing is deleted until the file is fixed and the app restarted. Hand-edit only. |

The poll, pool and cache rows above, from `transcript_page_cache_size` through `speech_streaming_enabled`, are Settings > Performance limits, each with a hard range and a Light machine preset value: [performance](../performance/performance.md).

### Jobs notifications and coverage

| Key | Default | Effect |
| --- | --- | --- |
| `pushover_api_token` / `pushover_user_key` | `""` | Pushover credentials for the failure channel; both must be set. |
| `notify_on_failure` | `false` | Master switch: one push per failed run. |
| `notify_failure_streak` | `0` | Also push when N consecutive failures stack up (0 = off). |
| `jobs_coverage_interval_minutes` | `60` | Missed-fire coverage scan interval (0 = poll-only). |

### Secrets and tokens

| Key | Default | Effect |
| --- | --- | --- |
| `secrets` | `{}` | Named secret values referenced from `jobs.json` as `$secret:<key>` (webhook secrets, job env). |
| `api_tokens` | `[]` | Job-scoped bearer-token records minted from Settings — salted hashes only, never hand-edit. A job-scoped token can only call `POST /api/jobs/<id>/run` for its allowed jobs, and is sent in the `Authorization` header, never a URL. |
| `telegram_bot_token` / `telegram_chat_id` | `""` | Used only by the login lock-out alert; either empty sends none. |

The dataclass in `src/webapp_config.py` may still carry fields from the full app that the lite UI never reads; the tables above are the contract.

## `config/apps.json`

The Apps-tab registry, bat-based launchers only. Each row:

```json
{ "id": "...", "name": "...", "kind": "streamlit | webapp | tunnel | tray",
  "bat_path": "...", "added_at": "...", "autostart": false }
```

Coding projects are not stored here: the tab discovers them live from `projects_dir`. Scan flow: **Scan for new apps** in Settings calls `/api/apps/scan`, which returns a diff for a checklist dialog; the selections are persisted through `/api/apps/save`.

## `config/jobs.json`

`{"jobs": [...]}`, empty by default. The full job schema (kinds, schedules, params, webhooks, env and secrets, alerting) is in [Jobs tab](../jobs/jobs-tab.md).

## Registered trays (Apps tab)

A `tray` row is a sister project's `tray.bat` that references the shared `tray_lifecycle.ps1` helper; the scan flow recognises it. When this tray starts, right after it tries to bring its own webapp up, it walks every autostart-enabled tray one at a time, in the registry's alphabetical order, waiting for each to report ready (its `/healthz` and `/api/version` answering on its `.fleet.toml`'s declared `port`, over HTTPS or HTTP, serving the `git_sha` its repo is at; or a fixed delay when no port is declared) before starting the next, so several Python processes never boot at once. The walk does not depend on the webapp coming up (a missed ready-wait writes its reason to `webapp/registered_trays.log` and the sister trays launch anyway), and one tray failing does not block the rest. A port that accepts connections but does not answer is logged as `bound_not_answering` and retried, never counted ready or launched over; one answering on another `git_sha` than its repo's `HEAD` is logged as `stale` and left for that repo's `tray.bat --restart`. A tray launched this way is started, not managed: `tray.bat --restart` never touches another repo's tray.

## Phone access

**Settings > Connections > Phone access** shows this PC's active private or VPN addresses and a QR code for the one in use, with the scheme and port and no password or token. Each hostname (`tailnet_host`, the passkey hostname, this PC's own domain name) is compared with those addresses: **Points here**, **Points elsewhere** (DNS gives an address no active adapter has, as after a VPN reconnect) or **Not checked** (the lookup failed, or the adapters could not be read). On Windows the lookup asks DNS only, because the system resolver answers this PC's own name from its adapters. **Points here** does not promise a phone can connect.
