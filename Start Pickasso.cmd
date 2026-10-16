@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_pickasso.ps1" %*
set "pickassoExitCode=%errorlevel%"
if not "%pickassoExitCode%"=="0" (
    echo.
    echo Pickasso could not start. See the message above.
    pause
)
exit /b %pickassoExitCode%
