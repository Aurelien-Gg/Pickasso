@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_pickasso.ps1" -SetupOnly
set "pickassoExitCode=%errorlevel%"
if not "%pickassoExitCode%"=="0" (
    echo.
    echo Setup did not finish. See the message above.
)
if /i not "%~1"=="--no-pause" pause
exit /b %pickassoExitCode%
