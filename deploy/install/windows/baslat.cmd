@echo off
rem Kelepir Radar: starts the local panel (http://127.0.0.1:8765 by default) and opens the browser.
rem kur.ps1 copies this file next to baslat.ps1 in the app root; the desktop shortcut points here.
rem All logic (kelepir-launcher.json, already-running check, restart after a crash) lives in baslat.ps1.
rem Arguments are passed on, e.g. "baslat.cmd --no-browser".
title Kelepir Radar
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0baslat.ps1" %*
if not "%ERRORLEVEL%"=="0" (
  echo.
  echo Kelepir Radar baslatilamadi ya da hatayla durdu. Yukaridaki mesaja bakin.
  pause
)
