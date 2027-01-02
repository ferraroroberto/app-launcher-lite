# Layout

```
app-launcher-lite/
├── tray.bat                   # the day-to-day entrypoint: starts or restarts the tray
├── setup.bat                  # one-shot fresh-clone installer, vendored; this app's after-install step is scripts/setup_after.bat
├── GLOSSARY.md                # the app's own words; shared words are in docs/fleet-glossary.md (vendored)
│
├── app/
│   ├── cli/                   # argparse dispatcher (commands/): tray | webapp | scan | session-host | run-job
│   ├── tray/                  # pystray icon: owns the webapp + cloudflared + session-host; watchdog, self-heal, the one forced restart after it (escalation.py), Tailscale helper
│   └── webapp/
│       ├── server.py          # FastAPI app: route registration, auth gating, WS proxy
│       ├── restart_targets.py # the build readout's restart sheet: its two targets (app, session-host + live session count) and the passkey guard
│       ├── manager.py         # adopt-or-spawn webapp lifecycle
│       ├── serve.py           # the one launch entry: hypercorn (HTTP/2 over TLS) on the selector loop, uvicorn as the fallback
│       ├── shell_html.py      # splices static/views/*.html into index.html where its include markers sit
│       ├── static_trim.py     # strips comments from the JS modules the static mount serves
│       ├── module_preload.py  # expands index.html's modulepreload markers into one link per module of an entry's import graph
│       ├── demand_cache.py    # a slow read kept in memory and rebuilt in the background while it is polled
│       ├── worktree_sweep.py  # when the worktree sweep runs: lane end, issue closed, webapp start, a viewed Board
│       ├── supervisor.py      # the lifespan loop that probes each moving part of a session and flags it (src/supervisor/)
│       ├── web_push_watch.py  # the Board events pushed to subscribed phones while nobody has the app open
│       ├── usage_mount.py     # mounts the usage log and answers an automated browser's events without storing them
│       ├── hot_poll.py        # bounded builds for the polls that read live transcripts
│       ├── perf_apply.py      # resizes the thread pools to the Settings > Performance limits after a save and at boot
│       ├── session_host/      # loopback PTY host on :8466: owns every agent ConPTY; a second HTTP
│       │                      #   surface with its own server.py, so the webapp mounts nothing from it
│       ├── routers/           # split API routers: config, sessions, session_transcript, apps, jobs*, board*,
│       │                      #   team_os, documents, tokens, auth, webauthn, desktop_screen, email_status (Settings > Email state), ...
│       └── static/            # SPA shell + PWA manifest + icons + vendored components
│           ├── views/         # each view's markup (panes, dialogs, overlays), spliced into index.html when served
│           ├── apps/ board/ jobs/ team-os/ settings/    # one folder of modules per tab, beside the tab's entry .js
│           ├── bundles/     # one file per view bundle: what lazy code import()s, so a bundle is one download, not one per module
│           ├── chat/ terminal/ changes/ links/ screen/ shared/   # the session overlay's panes and the modules several views import
│           ├── styles/        # the app's own CSS: base.css (tokens, tabs, shell) + one file per view, linked in cascade order
│           └── _vendored/     # components vendored byte-for-byte from project-scaffolding
│
├── src/                        # logic layer (no UI imports); flat modules first, then one subpackage per domain
│   ├── app_config.py           # log level, webapp embed section, the webapp port
│   ├── webapp_config.py        # host / scan paths / agent settings / secrets / terminal knobs
│   ├── webapp_settings/        # webapp_config's parts: values.py holds the defaults and value sets every field validates against, performance.py is the speed-limit table and presets, config_file.py reads the file and refuses to save over an unreadable one, loaders.py reads each field, migrations.py carries legacy keys over
│   ├── agents.py               # coding-agent registry (Copilot CLI only) + PATH detection
│   ├── app_links.py            # the address and scheme of every app link: Open, Copy URL, Other ports
│   ├── remote_access.py        # the live private/VPN address and each hostname's verdict (here, stale, unknown): Phone access, the tray, app links
│   ├── registry.py             # apps registry (load / save / scan)
│   ├── scanner.py              # bat classifier + project-dir + team-os skill discovery
│   ├── session_host.py         # PtySession + SessionManager (ConPTY via pywinpty)
│   ├── session_host_*.py       # PTY-protocol scanning, composer state, input delivery, declared-path parsing
│   ├── session_hosting/        # session kinds + stop modes, child env, detached console sessions, deferred submit, request-body field reads
│   ├── supervisor/             # each moving part of a session: ok | down | unknown probes, the restart-once-then-flag engine, chief mailbox incidents
│   ├── vt_snapshot.py          # headless VT mirror per fullscreen session (reconnect snapshot); the pyte screens every capture replay uses
│   ├── audit.py                # terminal audit + per-session logs; session_retention.py is its daily sweep
│   ├── diagnostics.py          # log ring buffer + port-owner introspection
│   ├── ports_scan.py           # vendored: who listens on a TCP port; a refused or partial scan is unknown, never empty (diagnostics.py reads it)
│   ├── request_timing.py       # per-request queue/worker time, the budget table, in-flight peaks
│   ├── health_snapshot.py      # the read-only `scripts/launcher.py health` report
│   ├── performance_health.py   # the read-only health line under Settings > Performance
│   ├── monitoring/             # background samplers behind the read-only readings: the Apps tab port listeners and the hub's machine health (listeners_sampler.py); the PC load alerts the owner cleared (pc_alerts.py); the facts behind the header's health light (launcher_health.py); and the webapp's own output on disk (webapp_stderr.py) with the event-loop stall dumps (stall_watch.py); the last forced webapp restarts (heal_incidents.py), the evidence read around each (failure_evidence.py, network_check.py) and the likely cause it gives (failure_cause.py)
│   ├── static_versioning.py    # content-hash query strings for asset cache-busting
│   ├── stylesheet_bundle.py    # the linked stylesheets concatenated into the one /static/bundle.css
│   ├── static_bundles/         # js_bundle.py: main.js's module graph bundled at start by a pinned esbuild into /static/js-bundle/
│   ├── subprocess_flags.py     # the NO_WINDOW spawn-flag convention (single source)
│   ├── git_utils.py            # shared `git` subprocess runner; every git spawn goes through it
│   ├── installer.py            # setup.bat's work, vendored: venv, requirements, configs from samples (never overwriting), checklist
│   ├── installer_*.py          # setup.bat -MigrateFrom / -Replace / -InPlace and their [install.migrate] declaration, vendored
│   ├── git_upstream/           # ahead/behind against origin, the guarded fast-forward, ref_memo.py (a ref answer kept until the ref files change)
│   ├── package_sync/           # Packages card: the pin lines (pins.py), the repos that pin one (repos.py), what stops a move of a registry pin (index_pin.py), the card's payload (listing.py), where a row's version comes from and what clears its state (provenance.py), a base behind origin (origin.py), the preflight, one repo's move (move.py), the fleet's merge rule it asks (_vendored/), the merge requests a move closes (superseded.py), the sessions' turn states (turns.py), the waits for a quiet computer and an idle repo (waits.py), the asked-for restart (restart.py), whether a pin is live and a merged bump going live (live.py, golive.py, ticked by app/webapp/package_go_live.py), the releases on a second git host (second_host.py) and sending the ones it lacks (second_host_publish.py), which checkout and remotes they use, saved or detected (release_target.py), what Settings offers for them (release_setup.py), the run and its journal
│   ├── worktrees/              # leftover lane worktrees: contract.py (the copilot folder's sweep and safe remover, run as commands), facts.py, service.py (passes, Keep, Remove)
│   ├── documents/              # Settings > Documents: allowlist validation, path jail, read
│   ├── data_structure/         # Settings > Data structure: which of the app's SQLite files are shown (read by the vendored schema_routes.py)
│   ├── auth/                   # job-scoped API tokens, the passkey (WebAuthn) gate, the self-signed TLS certificate
│   ├── middleware/             # the webapp's auth gate: trust (loopback / tailnet), credentials, route guard table, bearer, the unreadable-config refusal
│   ├── clients/                # loopback HTTP clients (shared base, session-host), the local hub address (hub_endpoint.py, Lite's binding of the vendored src/hub_endpoint.py, read by every hub client) and the GitLab client (gitlab.py, and one project's merge requests in gitlab_mrs.py, via glab), the `gh` calls for a repo that itself lives on GitHub (gh_cli.py, github_prs.py), the folder-explorer status read behind Settings > Email (folder_explorer.py)
│   ├── launching/              # agent launch: Copilot flags (flags.py), the sub-agent model written into Copilot's settings (copilot_subagents.py), the `--model` of every headless Copilot run (headless_model.py), spawn helpers (launcher.py), the tray-restart check and which checkout a process runs from (process_checkout.py), the stop of a spawned child that never raises for one already gone (child_stop.py), the refusal to start a standalone webapp on a port already in use (port_guard.py, run by scripts/webapp.bat), the PowerShell script launcher (ps_script.py), setup.bat's app-side probes (install_checks.py), the package check before each start (requirements_sync.py)
│   ├── board/                  # Board backend: column assembly, session-state join, card summaries (card_summary.py), drawer exchange, proof reports, owner checks, the morning digest's gate (morning_digest.py), the viewed Board's single-flight forge refresh (view_refresh.py)
│   ├── chief/                  # the chief's plan, journal, answers, dispatch briefs and the named playbooks kept from them
│   ├── session_view/           # a live session's views: transcript pages, changed files, the Chat outbox, the screen renderer, the dialogs read off it (folder_trust.py, plan_review.py, permission_prompt.py)
│   ├── transcript_flavors/     # the Copilot transcript-line grammar (copilot.py, apply_patch.py) its turn-end reader (copilot_turn.py), the ask_user form and answers (ask_user_question.py) and the plan a plan-mode turn waits on (copilot_plan.py)
│   ├── desktop/                # the Screen view's PC side: capture, input, cursor, clipboard, the Prevent lock nudge (prevent_lock.py)
│   ├── jobs/, jobs_kinds/      # Jobs backend: config, scheduling, trigger, queue, reap, history, stats, coverage, webhooks,
│   │                           #   secrets; per-kind executors (batch / http_check / inline_shell / powershell / python / shell_wsl)
│   ├── progress/               # a long run a person watches: run_tracker.py counts its items, step_tracker.py keeps each item's steps with their times and reasons
│   └── ...                     # small single-purpose modules (password, login lockout, build info, boot autostart, runtime files, ...)
│
├── scripts/                    # launcher.py (thin entry point: sys.path shim -> app/cli/main), webapp.bat (webapp without the tray), webapp_tunnel_named.bat (uvicorn + cloudflared), and operator tools
│   ├── setup_after.bat         # setup.bat's after-install step: the card repoint after a migration, the Copilot offer
│   ├── verify-before-ship.ps1  # the pre-ship gate: disposable webapp + session-host, no tray needed
│   ├── run-e2e.ps1             # dev-loop e2e runner against the live tray
│   ├── restart-session-host.ps1 # confirmation-gated :8466 restart (see CLAUDE.md, session-host)
│   ├── tray_lifecycle.ps1      # the tray's start / restart / reclaim logic, used by tray.bat
│   ├── classify_e2e.py         # diff -> browser-slice routing
│   ├── shot_baseline.py        # the screenshot baseline stage
│   ├── *_ratchet.py            # one ratchet per concern, each wrapped by the gate (structure, docs, doc refs, dead code, ...)
│   ├── gen_icons.py            # icon generation (the icons are committed)
│   ├── gen_tailscale_cert.py   # Tailscale certificate provisioning + --check auto-renew
│   ├── gen_token.py            # bearer token rotate / clear
│   ├── webapp_port.py          # resolves the webapp port for the .bat files
│   ├── run_named_tunnel.py     # the Cloudflare named-tunnel runner
│   ├── probe_endpoint_timing.py # GET-only endpoint timing at a phone's poll spacing
│   ├── bench_requests.py       # p50/p95 benchmark of the slow-feeling requests + max in-flight
│
├── copilot/                    # the Copilot side: hooks, chief helpers, lane skills, their unittest suite (see below)
│   ├── hooks/                  # session-state, chief-inbox and chief-guard hooks and their templates
│   ├── skills/                 # issue-*, e2e, quick and the shared skills/_lib/ (chief_ops.py and friends)
│   ├── .github/skills/chief/   # the chief skill
│   └── tests/                  # its stdlib unittest suite, run by tests/unit/copilot/; grouped tests in *_tests/ folders, named so they shadow no package
│
├── tests/                      # pytest suite; shared helpers and the root conftest sit here, every test module in a folder below
│   ├── unit/                   # unit tests by domain (board, chief, clients, core, desktop, jobs, launching, pty, session_host, ...)
│   ├── api/                    # API tests by router (board, chief, config, documents, jobs, screen, webapp, nonblocking)
│   ├── e2e/                    # Playwright browser suite: one folder per tab, fixtures/ for the conftest's parts, shots/ for the baseline
│   ├── js/                     # plain-Node tests not yet placed in a unit domain; a new one goes beside its pytest wrapper
│   └── fixtures/               # recorded transcripts and sample files the tests read
│
├── docs/                       # durable reference, one topic per file; architecture.mmd is the structural diagram
│
├── config/                     # *.sample.json committed, real files gitignored (config, webapp_config, apps, jobs)
├── assets/                     # tray icon and Stream Deck button image, committed; wheels/ holds the pinned fleet-helpers wheel
│
└── webapp/                     # runtime state, gitignored except samples
    ├── certificates/           # cert.pem / key.pem from gen_tailscale_cert
    ├── cloudflared.yml         # your filled-in copy of the sample
    └── auth.log                # failed-login audit
```

## Stylesheets

`app/webapp/static/styles/` holds the app's own rules, cut into files of at most 1,000 lines. `index.html` links them one by one, and that link order is the cascade: a rule in a later file wins a tie against an earlier one exactly as it did when they were a single sheet.

- **Tokens, tabs, cards and the page header** live in `base.css`; the bottom-tab nav's token and overlay-hide rules are there, so they stay first.
- **A view's rules go in that view's file**: `settings.css`, `jobs.css`, `board.css`, `code.css`, `apps.css`, `team-os.css`, `terminal.css`, and `chat.css` / `chat-cards.css` for the transcript pane. Rules several views share go in `shared.css` (toasts, dialogs, row menus) or `lists.css` (collapsible cards, option rows, card lists).
- **A rule that overrides another stays after it.** The `wide.css` desktop media blocks restyle the views above, so they sit below those views' files; a new file goes where its rules must win, not alphabetically.
- **A file that would pass 1,000 lines splits at a section comment**, never inside a block, and its link goes right after the file it was cut from.
- **The browser fetches one stylesheet.** The source files stay separate, but at server start `src/stylesheet_bundle.py` concatenates every sheet `index.html` links, vendored ones included, in link order into `/static/bundle.css`, and the served page links only that: a phone queues behind a handful of connections per origin, so dozens of requests cost far more than one. A new file needs only its `<link>` in `index.html`; the bundled sheets must use no `@import`, `@charset` or relative `url()`, which `tests/unit/static_ui/test_stylesheet_bundle.py` pins. `xterm.css` loads lazily and goes first in the head, ahead of the bundle, so the app's terminal rules still override it.
- **Cache-busting is automatic**: `src/static_versioning.py` stamps the bundle URL with a content hash, which also covers `index.html`'s link order, so a reorder busts the immutable cache.
- **Tests read the sheets through `tests/_css.py`**, which concatenates them in `index.html`'s link order.

## Page shell

`app/webapp/static/index.html` is the shell: the head, the icon sprite, the bottom-tab nav, the toast and login mount points and the scripts. Everything a view draws lives in `app/webapp/static/views/<name>.html`, named for its view (`board-pane.html`, `jobs-dialogs.html`, `overlays.html`), and `index.html` pulls each in with a marker line on its own:

```html
<!-- @include views/board/board-pane.html -->
```

- **The server splices, the browser sees one page.** `app/webapp/shell_html.py` replaces each marker with its fragment's text, so `GET /` returns the same bytes a single-file `index.html` would, with no client-side render and no first-paint gap. A module's import-time `getElementById` therefore still finds its element.
- **Marker order is document order.** A dialog moves only by moving its marker or its text, never by renaming a fragment; a fragment holds contiguous markup, indented as it sits in the page.
- **A new view's markup goes in its own fragment**, with a marker where it belongs in `index.html`. The shell stays under 1,000 lines and holds no pane or dialog; `tests/unit/shell/test_shell_html.py` pins both.
- **Fragments do not nest and must sit under `views/`.** The page cache keys on `index.html` and every fragment, so an edit on disk shows on the next load without a restart.
- **Tests that read the page as source go through `assemble_shell`**, not `read_text`, so they see the fragments.

## Structure ratchet

`fleet_ratchets.structure_ratchet` (the pinned `fleet-ratchets` package, one line in `requirements-gate.txt`) runs in the pre-ship gate. It fails a new file over 1,000 lines, a new function over 100 lines, a directory past 40 modules, a `src` file that imports `app`, and a root folder the declared shape does not list. A finding already in `.structure-ratchet-baseline.json` may not grow past its recorded size. Shrinking one means lowering the baseline with `--update-baseline`; raising or adding an entry needs `--allow-additions`, which shows in review.

- **Shared helpers are not in the tree:** the ones every fleet app uses (build identity, sign-in, restart and Pull, usage log and the rest) come from the pinned `fleet-helpers` package, which `src/__init__.py` puts on `src`, so `from src.build_info import ...` works as for a local file. A local file of the same name wins. The package's release wheel is committed in `assets/wheels/` and installed from there.
- **Where new code goes:** a view's browser code in `app/webapp/static/`, its API in `app/webapp/routers/`, logic with no UI import in `src/`, tests under `tests/unit/<domain>/` (logic), `tests/api/<router>/` (routers) or `tests/e2e/<tab>/` (browser), a Node test of a browser module beside the pytest wrapper that runs it, never loose in `tests/` or `tests/e2e/`, which hold only shared helpers and the conftests. A new module in a full directory goes in a subpackage (`src/notify/`, `src/jobs_kinds/` and `src/transcript_flavors/` are the pattern), never loose in the directory.
- **Second HTTP surface:** the session-host is `app/webapp/session_host/`, the shape's home for a separately bound listener: it has its own `server.py` and entry point (`scripts/launcher.py session-host`), and the webapp only reaches it over loopback HTTP through `src/clients/session.py`.
- **Declared shape:** `webapp-tray`, with `webapp/` and `copilot/` as extra roots. `webapp/` is the tray's runtime-state folder, and almost all of it is gitignored. The preset itself lists `assets/` and `config/`.
- **`copilot/` is the agent side, not the app.** It holds what the Copilot CLI runs (hooks, skills, the chief's helpers), so one clone carries both the launcher and its chief. It is Lite's own code, edited here like the rest of the repo. It came from fleet-config-lite and keeps that repo's layout, so every relative path and `parents[N]` lookup in it works unchanged. `copilot/install.py` (with `install.ps1` a thin wrapper that forwards to it) installs and removes the hooks and skills under `~/.copilot` and migrates a machine off the old install. `tests/unit/copilot/test_copilot_tree.py` runs its suite in child interpreters, one per test module. The launcher reaches it only by path (`fleet_config_dir`, default `copilot/`): the chief runs there, and the Board loads its helpers from there. Nothing in `src/` or `app/` imports from it. The ratchets scan it like any other code, so its existing findings are baselined until a change fixes them.
- **Flat directories:** `src/` is under the limit because its domains sit in subpackages; a new module goes in its domain's package, not loose in `src/`. `app/webapp/static/` is under the limit because its views' modules, stylesheets and markup fragments sit in subfolders (`board/chief/`, `board/owner/`, `chat/transcript/`, `chat/snapshot/`, `styles/board/`, `views/board/`, `views/jobs/`); a new module goes in its view's folder, not loose beside `main.js`.
- **The e2e conftest is a registrar.** `tests/e2e/conftest.py` holds the pytest hooks, the `_autoboot_server` session fixture and the fixtures it re-exports; the code behind them is in `tests/e2e/fixtures/`: `env.py` (paths, env-var names, run state), `waits.py` (waiting helpers and timeout budgets), `ui.py` (page-driving helpers), `processes.py` (spawning and leak scans), `autoboot.py` (the disposable servers' boot and isolation checks), `launch_target.py`, `sessions.py`, `pages.py` and `capture.py` (what only a design-surface capture changes).
- **Oversized files and functions:** every one over the limits is in the baseline at its current size. Splitting them is separate work, and a split lowers its entry.
