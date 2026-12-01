@echo off
rem Kelepir Radar (Setup.exe install): starts the app WITH a console window, for troubleshooting.
rem Normal starts use baslat.vbs (no window). Arguments are passed on, e.g. "baslat.cmd --no-browser".
title Kelepir Radar
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0baslat.ps1" --console %*
if not "%ERRORLEVEL%"=="0" (
  echo.
  echo Kelepir Radar baslatilamadi ya da hatayla durdu. Yukaridaki mesajlara bakin.
  pause
)
