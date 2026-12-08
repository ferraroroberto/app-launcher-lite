@echo off
chcp 65001 >nul
REM ============================================================================
REM  AppLauncherLite TRAY - tray icon that owns a long-lived service lifecycle
REM ----------------------------------------------------------------------------
REM  Rebuilt from project-scaffolding's tray.bat.template (project-scaffolding#54
REM  / #144, app-launcher#423). Everything below the four ADAPT values is the
REM  orphan-proof reclaim-then-start machinery and is copied verbatim, so this
REM  file matches every sister tray. Full reasoning: scaffold
REM  docs/windows-tray.md + project-scaffolding#29.
REM
REM  Launch this on login (Startup folder) for always-on phone-first launcher.
REM
REM  Idempotent:
REM    tray.bat              -> no-op if an AppLauncherLite tray is already running
REM    tray.bat --restart    -> stop the running tray (and its service tree) and
REM                             start a fresh one; refuses when another checkout
REM                             of this app holds an owned port
REM    tray.bat --restart --replace-other-checkout
REM                          -> also stop that other checkout's tray and holder
REM
REM  Detection matches the tray process by command line + this project's .venv
REM  path via CIM, then kills BY PID with /T. We never blanket-kill pythonw, so
REM  other apps' trays and any unrelated python processes are untouched.
REM
REM  The full detect -> kill -> reclaim -> start -> verify lifecycle lives in
REM  the repo-local forked scripts\tray_lifecycle.ps1 (a declared fork: zero
REM  external dependencies), shelled to as a script file, NOT in
REM  cmd-side `for /f` output capture or inline `powershell -Command "..."`.
REM  Both cmd shapes have failed under non-interactive nested callers (Git Bash
REM  -> `cmd /c "tray.bat --restart"`, or a finisher skill's Bash tool): detect
REM  output came back empty, nothing was killed, and --restart silently degraded
REM  to a plain start that adopted the stale webapp and reported success.
REM  Delegating once to PowerShell makes behavior identical from any caller and
REM  lets stale git_sha verification fail loudly (project-scaffolding#54).
REM
REM  --restart is orphan-proof: besides killing the tray subtree, it reclaims
REM  this app's owned service ports by their owning PID, regardless of process
REM  parentage. A service child that got detached from its tray (a stale process
REM  from an earlier run) would otherwise survive a subtree kill, block the fresh
REM  tray from binding, and keep serving the old build while the restart reports
REM  success. The reclaim is scoped to processes whose CommandLine is under THIS
REM  repo's .venv (NOT the process image path): a venv-launched pythonw re-execs
REM  the base interpreter, so .Path reports the shared base python while only the
REM  CommandLine still carries the .venv path. Matching the image path would miss
REM  the real service; the CommandLine scope keeps the sweep on THIS repo only.
REM
REM  Mutex-shared ports (a port another app may legitimately own) must NOT go in
REM  the OWNED_PORTS reclaim list -- reclaiming one would kill the sibling.
REM
REM  IMPORTANT: the :8466 session-host is linked-but-independent -- it hosts the
REM  user's live Coding / PTY sessions, is spawned DETACHED so a `taskkill /T`
REM  subtree kill cannot reach it, and is re-adopted by the fresh tray on start.
REM  It is deliberately NOT in OWNED_PORTS below (reclaiming it would kill those
REM  sessions). Only the webapp port (config.json webapp.port), which this tray definitively owns
REM  and cycles, is reclaimed.
REM ============================================================================

setlocal EnableDelayedExpansion
REM  Clear an APP_NAME the caller already carries: the usual restart route is an
REM  agent in a session that inherited the old leaked value (app-launcher#963).
set "APP_NAME="
set "SCRIPT_DIR=%~dp0"
REM  `%~dp0` always ends in a trailing backslash, which is what the path joins
REM  below want -- but NOT what a quoted argument can carry. Windows argv parsing
REM  treats an odd run of backslashes before a closing quote as escaping that
REM  quote, so `-ScriptDir "%SCRIPT_DIR%"` swallows the rest of the command line
REM  and every later switch (-TrayMatch, -Ports, ...) arrives EMPTY -- detect
REM  matches nothing, reclaim reclaims nothing, and --restart silently degrades
REM  to the adopt-the-stale-build start this template exists to prevent
REM  (project-scaffolding#145). Pass the de-slashed copy as the argument.
set "SCRIPT_DIR_ARG=%SCRIPT_DIR:~0,-1%"

cd /d "%SCRIPT_DIR%" || exit /b 1

REM === ADAPT (1/4): short app name, used in messages + the start window title ===
REM  Namespaced, never a bare APP_NAME: setlocal hides a variable from the
REM  calling console but NOT from children, so the whole tray -> service chain
REM  inherits it, and so does every session and app it spawns -- where APP_NAME
REM  is another project's own config key (app-launcher#963).
set "TRAY_APP_NAME=AppLauncherLite"
REM === ADAPT (2/4): the args python is started with to launch the tray,
REM     e.g. "scripts\launcher.py tray"  or  "-m tray" ===
set "TRAY_LAUNCH=scripts\launcher.py tray"

set "WANT_RESTART="
if /i "%~1"=="--restart" set "WANT_RESTART=1"
if /i "%~1"=="-r"        set "WANT_RESTART=1"
set "REPLACE_ARG="
if /i "%~2"=="--replace-other-checkout" set "REPLACE_ARG=-ReplaceOtherCheckout"

REM === ADAPT (3/4): in the -TrayMatch below, replace with a regex matching
REM     THIS app's tray invocation, e.g. (scripts[\\/]+)?launcher\.py\s+tray  or  -m\s+tray
set "PS=C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
set "TRAY_VENV=%SCRIPT_DIR%.venv"
REM  Repo-local forked copy, the only lookup (no fleet-config dependency).
set "TRAY_PS=%~dp0scripts\tray_lifecycle.ps1"
if not exist "%TRAY_PS%" (
    echo ERROR: missing tray helper "%TRAY_PS%"
    echo        Fix: restore scripts\tray_lifecycle.ps1 from this repo's git history.
    exit /b 1
)

REM === ADAPT (4/4): this tray's exclusively-owned ports as a comma list.
REM     Exclude any mutex-shared port -- see the :8466 note above. ===
REM  The webapp port is config\config.json webapp.port (default 8465 when unset),
REM  read through the same resolver the Python code uses; the literal is the
REM  fallback if the venv python cannot answer.
set "OWNED_PORTS=8465"
if exist "%TRAY_VENV%\Scripts\python.exe" for /f "usebackq delims=" %%P in (`"%TRAY_VENV%\Scripts\python.exe" -m scripts.webapp_port`) do set "OWNED_PORTS=%%P"
REM  The build check's one URL when the webapp serves HTTPS (Serve over + the certificate pair), so
REM  a failure names the HTTPS reason, not a later plain-HTTP attempt. Blank otherwise: the helper
REM  then probes https and http on the first owned port.
set "VERSION_URL="
if exist "%TRAY_VENV%\Scripts\python.exe" for /f "usebackq delims=" %%U in (`"%TRAY_VENV%\Scripts\python.exe" -m scripts.webapp_port --version-url`) do set "VERSION_URL=%%U"

set "RESTART_ARG="
if defined WANT_RESTART set "RESTART_ARG=-Restart"

REM  Start the helper through the repo launcher: it reads the effective execution policy and, under
REM  AllSigned / Restricted, loads the script as a ScriptBlock instead of `-File` (which refuses an
REM  unsigned file), leaving the policy as the machine set it. Without the venv it is the plain -File.
REM  No parenthesised if-block: a path holding ")" would end it early.
if not exist "%TRAY_VENV%\Scripts\python.exe" goto :plain_start
"%TRAY_VENV%\Scripts\python.exe" -m src.launching.ps_script "%TRAY_PS%" launch -AppName "%TRAY_APP_NAME%" -ScriptDir "%SCRIPT_DIR_ARG%" -VenvDir "%TRAY_VENV%" -TrayMatch "(scripts[\\/]+)?launcher\.py\s+tray" -Ports "%OWNED_PORTS%" -TrayLaunch "%TRAY_LAUNCH%" -VersionUrl "%VERSION_URL%" !RESTART_ARG! !REPLACE_ARG!
exit /b %ERRORLEVEL%

:plain_start
%PS% -NoProfile -NonInteractive -File "%TRAY_PS%" launch -AppName "%TRAY_APP_NAME%" -ScriptDir "%SCRIPT_DIR_ARG%" -VenvDir "%TRAY_VENV%" -TrayMatch "(scripts[\\/]+)?launcher\.py\s+tray" -Ports "%OWNED_PORTS%" -TrayLaunch "%TRAY_LAUNCH%" -VersionUrl "%VERSION_URL%" !RESTART_ARG! !REPLACE_ARG!
exit /b %ERRORLEVEL%
