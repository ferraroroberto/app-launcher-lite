# Project Instructions

## This repository
**App Launcher Lite**: an experiment that runs the full [app-launcher](https://github.com/ferraroroberto/app-launcher) with **GitHub Copilot CLI** as its only coding agent and **GitLab (`glab`)** as its only forge, built on this PC and installable on any Windows machine. Five tabs: **Coding**, **Apps**, **Jobs**, **Team OS** and **Board**, plus **Settings** behind the ⚙ gear. It keeps app-launcher's paths and module names so `/upstream-sync` stays cheap: the agent sits behind `src/agents.py` (only `copilot`) and `src/launching/flags.py::build_copilot_flags`, the forge behind `src/clients/gitlab.py` (every webapp `glab` call runs through `src/clients/glab_cli.py`). `.fleet.toml` `[upstream]` records the app-launcher commit the tree matches. The Copilot side (hooks writing `~/.copilot/app-launcher-lite-state/`, the chief and the lane skills) is Lite's own `copilot/` folder, installed by `copilot/install.ps1`; a machine on the old fleet-config-lite companion repo moves over with `docs/setup/migrating-from-fleet-config-lite.md`. Setup and usage: `README.md`.

**Not carried over from app-launcher:** Telegram (no job alerts or channel setup; only the vendored login alert keeps `telegram_bot_token` and `telegram_chat_id`), Life OS, inspiration, OCR/TTS, the other agents' usage and quota tiles (Lite's Code tab has its own Copilot Usage card), the context filter, other coding agents, GitHub Actions CI cards, screen time, the remote power guard, process auto-restart, the perf ledger and `/delegate`. A sync from upstream skips them. Copilot facts are probed, never assumed: what is not proven live stays `unknown` in code and docs (`copilot/scripts/copilot_probe.py`).

**Project specifics:**

- **Stack:** FastAPI + vanilla JS — **not** Streamlit; do not introduce Streamlit. Contributors run no build step: at start the server bundles the ES modules with a pinned esbuild (`src/static_bundles/js_bundle.py`, via `npx`), and without Node the page loads the separate modules. An e2e test that imports a live module by URL is marked `unbundled`.
- **Config & secrets:** the only `.env` key is an optional `GITLAB_TOKEN` (`src/clients/glab_signin.py`, git-ignored). Project config in `config/config.json` (committed template only); runtime UI prefs + secrets in `config/webapp_config.json` (gitignored). The Copilot, GitLab and Team OS fields (`copilot_models`, `copilot_model`, `copilot_effort`, `copilot_context`, `copilot_autopilot`, `gitlab_group`, `gitlab_host`, `gitlab_token_location`, `team_os_dir`, `skill_sources`, `email_enabled`) live in `src/webapp_config.py`; keep `config/webapp_config.sample.json` in sync with it.
- **Registries:** apps in `config/apps.json` (gitignored, committed sample `config/apps.sample.json`), every row carrying a `kind` — `streamlit` | `webapp` | `tunnel` | `tray` — which back the **Apps** tab; jobs in `config/jobs.json`. **Coding** and **Team OS** need no registry (they list directories live).
- **Every `git` spawn goes through `src/git_utils.run_git` (#1111).** It carries `git_env()`'s `GIT_OPTIONAL_LOCKS=0`; this repo is the fleet's only *fleet-wide* git reader (`/api/claude-code/git-status` fans `git status` across every sibling repo), so a spawn without it strands 0-byte `.git/index.lock` files fleet-wide (fleet-config#939, #667). The conventions ratchet's `git-wrapper` rule (baseline zero) fails the build on a hand-rolled `git` spawn outside it, and `tests/unit/repo/test_git_spawn_gate.py` pins that the wrapper's own spawns pass `env=`. Never delete a stale lock you find, report it.
- **Gate ratchets.** Each is a gate stage running `python -m fleet_ratchets.<name>_ratchet` from the pinned `fleet-ratchets` package (one line in `requirements-gate.txt`; the wheel is a public HTTPS download, no GitHub account), configured in its `.fleet.toml` table; the rule, its exit codes and how to fix a hit are in `docs/<name>-ratchet.md`. All but comment are never path-routed, and `tests/unit/repo/test_ratchet_gate_stages.py` runs the gate's real stage text to pin the exit-3 failure for docs, structure, instruction, doc-refs, dead-code and conventions. Stage detail: `docs/performance/verification.md`.
  - `[static_ratchet]`: `docs/ratchets/code/static-ratchet.md`. Needs Node and ruff in the gate's venv.
  - `[comment_ratchet]`: `docs/ratchets/code/comment-ratchet.md`.
  - `[docs_ratchet]`: `docs/ratchets/writing/docs-ratchet.md`.
  - `[structure_ratchet]`: `docs/ratchets/code/structure-ratchet.md`. Shape `webapp-tray`; where new code goes: `docs/layout.md`; splitting a baselined offender is its own issue.
  - `[instruction_ratchet]`: `docs/ratchets/writing/instruction-ratchet.md`.
  - `[doc_refs_ratchet]`: `docs/ratchets/writing/doc-refs-ratchet.md`.
  - `[dead_code_ratchet]`: `docs/ratchets/code/dead-code-ratchet.md`. Remove a baselined entry by hand with its definition: the `--update-baseline` hint misleads here.
  - `[conventions_ratchet]`: `docs/ratchets/code/conventions-ratchet.md`. Local: `git-wrapper` is `src/git_utils.py`, `must-use` is the pooled session in `src/clients/_loopback_http.py`, and `secret-compare` is off (`hmac.compare_digest` has six callers and no owning helper).
  - `[runtime_write_ratchet]`: `docs/ratchets/safety/runtime-write-ratchet.md`.
  - `[usage_track_ratchet]`: `docs/ratchets/web/usage-track-ratchet.md`. A feature counted on success calls `usage.track('<id>')` from `static/shell/usage.js`.
  - `[ux_surface_ratchet]`: `docs/ratchets/web/ux-surface-ratchet.md`.
  - `[design_lint_ratchet]`: `docs/ratchets/web/design-lint-ratchet.md`.
  - `[request_budget_ratchet]`: `docs/ratchets/web/request-budget-ratchet.md`. Local: the timing middleware is `app/webapp/observability.py` on this repo's own `src/request_timing.py` (its pools resize from Settings > Performance, so it is not the vendored file); router directory scans read through `src/skill_repo/stat_cache.py`'s `DirListingCache`; a stoppable browser poll uses `_vendored/data/poll/` (`startPoll`), and `shared/poll.js` is the page-lifetime variant.
  - `[windows_only_ratchet]`: `docs/ratchets/testing/windows-only-ratchet.md`.
  - `[probe_fake_ratchet]`: `docs/ratchets/testing/probe-fake-ratchet.md`. A `MAC_NIGHTLY: unverified` gate line goes into the finish report and PR body.
  - `[port_host_ratchet]`: `docs/ratchets/machine/port-host-ratchet.md`. Ports and hosts come from ignored config through `src/app_config.py`, the hub address from `src/clients/hub_endpoint.py`.
  - `[install_standard_ratchet]`: `docs/ratchets/machine/install-standard-ratchet.md`.
  - `[clean_tree_ratchet]`: `docs/ratchets/machine/clean-tree-ratchet.md`. The smoke boots a disposable webapp on a free port with a scratch `APP_LAUNCHER_LITE_DATA_DIR`, never `:8465` or `:8466`.
  - `[personal_data_ratchet]`: `docs/ratchets/safety/personal-data-ratchet.md`.
  - `[glossary_ratchet]`: `docs/ratchets/writing/glossary-ratchet.md`.
  - `[start_here_ratchet]`: `docs/ratchets/writing/start-here-ratchet.md`.
- **Surface map.** A PR that changes what a person can see or do updates its entry in `docs/ux-surfaces.yaml` in the same PR; a menu a vendored row-menu builds is stamped at its `attach` call site.
- **Test-to-code ratchet (#1753).** The gate fails when code lines under `tests/` over `src/` + `app/` rise above `.fleet.toml` `[test_weight] ratio_ceiling`; exit 3 (count not established) is a failure. After a trim, `python -m scripts.suite_weight_ratchet --update` lowers it; `--raise-ceiling` is the only way up, and its PR says why. Detail: `docs/performance/verification.md`.
- **Docs links resolve (#1752).** `tests/unit/repo/test_docs_links.py` fails the build on a relative link or `#anchor` in `README.md`, `CLAUDE.md` or `docs/*.md` that does not resolve; fix a moved section's inbound links in the same PR.
- **Verification — the pre-ship gate is `C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1`** (boots its own disposable webapp + session-host, no tray needed); run it before declaring any webapp/launcher/session-host change done. Detail: [`docs/performance/verification.md`](docs/performance/verification.md).
  - **Never pipe the gate (#1086).** A pipeline's status is its *last* command's, so `verify-before-ship.ps1 | tail -40` reports `tail`'s exit code. Redirect and read the file: `C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1 > gate.log 2>&1; echo "exit=$?"` then `tail -40 gate.log`. Where a pipe is unavoidable, assert on the final line, `GATE-RESULT: PASS` / `GATE-RESULT: FAIL`; its *absence* (killed, timed out, never parsed) is not a pass either. Under bash, `${PIPESTATUS[0]}` works too.
  - Dev loop with the tray up: `.\scripts\run-e2e.ps1` (both projections) or `--browser chromium` for a faster pass. Targeting the live `:8465` tray is an explicit opt-in (#386): the script sets `LAUNCHER_E2E_LIVE=1`; a bare `pytest tests/e2e` (no `LAUNCHER_E2E_AUTOBOOT=1` either) exits with a guard message. Never point ad-hoc pytest at the live webapp.
  - Suite = `tests/e2e/shell/test_smoke.py` plus one regression test per closed iPhone bite; `tests/e2e/` is its own index. PTY write-boundary byte-loss has a non-browser guard, `tests/unit/session_host/test_session_host_pty_realpty.py`. Non-browser suite alone: `pytest tests -m "not smoke" -v`.
  - **Screenshot baseline (#1820):** the gate's last stage compares `tests/e2e/shots/`; a move-only PR touches no PNG, a deliberate UI change re-baselines in the same PR. Procedure: [`docs/performance/verification.md`](docs/performance/verification.md).
  - **Modal contract (#545): a dialog has a header ✕ close plus one full-width primary action.**
  - **WebKit/iPhone is opt-in per test (#1220):** only a test marked `iphone` also runs on WebKit/iPhone, and a new test that measures anything visual gets `@pytest.mark.iphone`. What qualifies and the test that enforces it: `docs/performance/verification.md`.
  - **The e2e phase is diff-proportionate (#568):** `scripts/classify_e2e.py` routes the browser slice against `main` (skip, static, surface or full); uncertainty escalates to full, never narrows. Tiers and rules: [`docs/performance/verification.md`](docs/performance/verification.md).
  - **Gate runtime is a property of this host: re-measure before trusting any figure** (#1512, #1515). Worker counts, serial tests and reading a wedged run: [`docs/performance/verification.md`](docs/performance/verification.md).
- **Restart and verify before hand-off** — procedure: [`docs/sessions/restart-and-liveness.md`](docs/sessions/restart-and-liveness.md). Recipe: after the gate passes (unless I said not to), run the one command `.\.venv\Scripts\python.exe -m src.launching.restart_check restart` (`./.venv/Scripts/python.exe` in Git Bash; same in every shell). It snapshots, runs `tray.bat --restart` by absolute path (reclaims `:8465`, preserves `:8466`), then verifies with a bounded poll of `GET /api/version` that passes only on a new `pid` plus `git_sha` matching `HEAD`; exit 1/2 = not confirmed, never "live". Never type a bare `tray.bat --restart`: it is not found from any shell here (`.\tray.bat` in PowerShell, `./tray.bat` in Git Bash), and `cmd.exe /c "tray.bat --restart"` from Git Bash exits 0 having restarted nothing. A session-host-path change is not live until `:8466` restarts: gate on `session_host.stale_relevant` (`true` → report "merged, not yet live"), and never restart `:8466` as a side effect of finishing an issue.

## session-host
- what/why: the `:8466` session-host (`app/webapp/session_host/` (including `app/webapp/session_host/pools.py`), `app/__init__.py`, `app/webapp/__init__.py`, `src/__init__.py`, `src/agents.py`, `src/app_config.py`, `src/audit.py`, `src/build_info.py`, `src/safe_files/safe_body.py`, `src/chief/__init__.py`, `src/chief/copilot_state.py`, `src/chief_session_end.py`, `src/diagnostics.py`, `src/env_path.py`, `src/ports_scan.py`, `src/runtime_files.py`, `src/session_host.py`, `src/session_host_composer.py`, `src/session_host_input.py`, `src/session_host_scan.py`, `src/session_hosting/`, `src/subprocess_flags.py`, `src/vt_snapshot.py`, and `src.build_info` from the pinned `fleet-helpers` package) hosts the user's live Coding/PTY sessions. Spawned detached from the tray subtree (`cmd /c start`, re-parented per project-scaffolding#35) so a `taskkill /T` subtree kill can't reach it, and the fresh tray re-adopts it; deliberately excluded from `tray.bat --restart`'s port-reclaim sweep to protect those live sessions (#611/#615).
- path list: that list is the server module's **first-party import closure**; `tests/unit/session_host/test_session_host_paths.py` fails when it drifts (#923), so add a module here in the same PR that makes the session-host import it. Scope and deliberate omissions (`src/console_input.py`, #967): [`docs/sessions/restart-and-liveness.md`](docs/sessions/restart-and-liveness.md).
- update command: `.venv\Scripts\python.exe -m src.launching.ps_script scripts\restart-session-host.ps1 -Confirm` (manual/operator-only: kills every live PTY including a standing fleet chief, never part of a ship flow; bare, without `-Confirm`, it exits 1 and does nothing). What it wraps and how it confirms: [`docs/sessions/restart-and-liveness.md`](docs/sessions/restart-and-liveness.md).
- liveness signal: `GET /api/version`'s `session_host.freshness`, one of `unreachable`, `unknown`, `fresh`, `stale-irrelevant`, `stale-relevant`, `stale-unknown`; it folds `reachable`, `stale` (the raw sha-diff fact) and `stale_relevant` (whether a declared path here was actually touched — #635), which stay in the payload
- NOT restarted/deployed by: `tray.bat --restart`

## Internal architecture

[`docs/architecture.mmd`](docs/architecture.mmd) is a hand-authored Mermaid diagram of this repo's internal structure. Update it in the same PR as any material structural change (a new tab/router, a process split, a script relocated) — same anti-staleness contract as `.fleet.toml`. Only one slice is enforced: `tests/unit/repo/test_architecture_diagram.py` fails when a mounted router isn't named in the routers subgraph (#725); the rest is convention.

## UX surface
*The design-conformance gate the `/issue-{start,finish,yolo}` skills read (convention: `project-scaffolding#83`). This is a live, parseable block — the product is the FastAPI + static PWA under `app/webapp/`.*

- design spec applies: yes        # `no` would make the gate a permanent no-op; this repo serves a real PWA
- paths:
  - app/webapp/static/**/*.css
  - app/webapp/static/**/*.{js,html}
- key views:                      # single tabbed SPA served at `/`
  - /          (Coding · Apps · Jobs · Team OS · Board tabs, plus the Settings pane)

## CI expectations
- **There is no hosted CI.** The local gate is the contract; the hosted workflow is retired, so a PR shows no checks and nothing waits on one.
- **The Mac Mini nightly runs this repo** (`.fleet.toml` `[ci.nightly]`, run by project-scaffolding's `nightly-mac`): the unit leg without `windows_only` tests and the iPhone-projection browser leg, on a fresh `.venv` from `requirements.txt` with the `config/` samples. A red night is fixed first. Mark a test that needs Windows `@pytest.mark.windows_only`; make one that pins a Windows path by accident portable. Detail: [`docs/performance/verification.md`](docs/performance/verification.md).

## E2E browser suite — local gate only
Reasoning and examples: [`docs/performance/e2e-conventions.md`](docs/performance/e2e-conventions.md).

- **A timeout in a flaky leg is a flake, not the diff, so rerun once** (PTY input delivery #58, the webkit kill test #286). The real-agent replay pin (#444) is load-sensitive: a red there means check host load. Tunables: `docs/performance/e2e-conventions.md`.
- **Mock non-deterministic boot fetches before `goto()`, don't widen a timeout** (#510).
- **Poll with the fake clock** (`tests/e2e/_fake_clock.py`) and wait on requests (`wait_until`, `flush_requests`); never sleep on a guess (#1376).
- **Assert on a polled-re-render surface** only through auto-retrying `expect()` or `stable_read` / `stable_eval`, never a raw `evaluate()` / `bounding_box()` read (#680, #1346).
- **A test that opens the terminal overlay uses `E2E_OVERLAY_OPEN_MS` (#887), never a literal.**
- **One default wait, 15s: actions, navigation, `expect()`, `wait_until`** (`E2E_DEFAULT_TIMEOUT_MS`, #186), so a hang names its locator.

## Naming

Before naming anything, read the fleet glossary (`docs/fleet-glossary.md`) and this repo's `GLOSSARY.md`. The glossary ratchet (`fleet_ratchets.glossary_ratchet`) in the gate fails a new use of a word either lists under _Avoid_.
