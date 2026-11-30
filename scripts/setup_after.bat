@echo off
REM  This app's after-install step, called by setup.bat (project-scaffolding
REM  docs/installer.md). A verified migration moves app cards still pointing at a
REM  -new or -e2e copy beside this folder (-InPlace and -Replace get here through
REM  their own -MigrateFrom). A plain run (also with -Startup) offers the Copilot
REM  hooks and skills (copilot\install.py).
REM  Keep this file ASCII-only.

for %%A in (%*) do if /i "%%~A"=="-MigrateFrom" goto :repoint

REM  -WhatIf changes nothing and -Json prints one report that nothing may follow.
for %%A in (%*) do for %%S in (-WhatIf -Json) do if /i "%%~A"=="%%S" exit /b 0

set "VENV_PY=%CD%\.venv\Scripts\python.exe"
echo.
echo The Copilot side (the session-state and chief hooks, and the issue skills) installs
echo into ~\.copilot. It writes nothing else: not ~\.claude, no trust or agent settings.
echo Coming from fleet-config-lite? Answer n and follow
echo docs\migrating-from-fleet-config-lite.md instead.
set "ANSWER="
set /p "ANSWER=Install it now? [y/N] "
if /i not "%ANSWER%"=="y" goto copilot_skipped
"%VENV_PY%" copilot\install.py || goto copilot_failed
goto copilot_done
:copilot_failed
echo.
echo The Copilot install did not finish. Fix what it printed, then run:
echo   .venv\Scripts\python.exe copilot\install.py
exit /b 1
:copilot_skipped
echo Skipped. Install it later with:
echo   .venv\Scripts\python.exe copilot\install.py
:copilot_done

echo.
echo ============================================================================
echo  Setup complete. Start the tray with:  tray.bat
echo  Or run the webapp standalone:        scripts\webapp.bat
echo ============================================================================
exit /b 0

:repoint
REM  Under -WhatIf the module only lists the cards it would move.
"%PY_EXE%" %PY_ARGS% -B -m src.launching.repoint_cards %*
exit /b %ERRORLEVEL%
