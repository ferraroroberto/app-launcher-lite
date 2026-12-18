# Fleet paths

Where the fleet's own folders are on this machine, and why this repo spells none of them. A Lite machine has no `~/.claude` and no fixed drive root, so code asks `src/fleet_paths.py` (vendored from project-scaffolding, `fleet_paths` in `.fleet.toml` `[vendored]`) instead.

## What resolves through it

| Setting or script | Answer |
|---|---|
| `projects_dir`, `apps_scan_root` default | the fleet root: `FLEET_ROOT`, else `fleet_root` in `~/.fleet/fleet.toml`, else the parent of this checkout |
| `team_os_dir` default | `<fleet root>/team-os` when that folder exists, else the sibling `../team-os` |
| `scripts/gen_icons.py` | `PROJECT_SCAFFOLDING_DIR`, else `<fleet root>/project-scaffolding`, else the sibling folder |

`FLEET_HOME` replaces `~/.fleet` for a test. An answer that is written but unusable (a relative path, a missing folder, a file that does not parse) is never trusted: the default falls back to the sibling folder and the reason goes to the debug log. A value saved in Settings always wins over the default.

`.\.venv\Scripts\python.exe -m src.fleet_paths --json` prints every path with its source; `unknown` carries its reason. The copilot installer reads `~/.fleet` through its own stdlib reader, `copilot/fleet_home.py` ([install](../copilot/docs/install.md)); it must run before this repo's `.venv` exists, so it does not import `src/`.

## What stays as it is

`fleet_config_dir` defaults to this checkout's own `copilot/` folder and the Copilot state lives under `~/.copilot/app-launcher-lite-state`. Neither is a machine path: a Lite machine's config repo is not where Lite's chief runs.

## `~/.claude` references

A Lite machine may have no `~/.claude`. Every reference is one of these, and none is read without a guard:

| Reference | Class | Why |
|---|---|---|
| `copilot/install.py` `claude_skills` | Claude-only, guarded | links the lane skills into `~/.claude/skills` only when that is a real folder; never written through a link, never created |
| `copilot/hooks/chief_guard.py` `FULL_FLEET_PATH_RE` | pattern | recognises a foreign full-fleet skill path in a command so the guard can refuse it; reads nothing |
| `scripts/box_lock_gate.ps1`, `scripts/design_lint_ratchet.py`, `scripts/instruction_ratchet.py` | vendored, guarded | byte-for-byte from project-scaffolding; a missing helper reads `NOT CONFIRMED` and the gate runs without it (box lock, design lint), and the global instructions file is read only when `repeated_text_global` is set, which this repo leaves off |
| `copilot/skills/_lib/**` docstrings naming `~/.claude/hooks/state` | port | the lane helpers are byte-identical to the full fleet's except `fleet_core/hooks_state.py`, which resolves the Copilot state folder; the text is the upstream wording |
| `.claude/skills` folders in `src/skill_repo`, `src/team_os`, `config/webapp_config.sample.json` | data | a skill pack's own layout, read when present |
| `scripts/tray_lifecycle.ps1`, `app/webapp/static/styles/base.css` | comment | name where the shared copy and the design spec live |

The board's state docstrings (`src/board`, `src/chief/plan.py`) used to name `~/.claude/hooks/state`; they name the Copilot state folder now.
