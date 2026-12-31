@echo off
setlocal
title Pickasso - Codex Voice
echo In Pickasso, open a volume and choose Codex ^> Connect first.
echo Match the code, accept it in Pickasso, then press F8 in this window.
echo Press F9 to mute or F8 again to stop voice.
echo.
wsl.exe --distribution Ubuntu --cd "%~dp0." --exec /bin/bash -l scripts/talk_to_pickasso.sh
set "voiceExit=%errorlevel%"
if not "%voiceExit%"=="0" pause
exit /b %voiceExit%
