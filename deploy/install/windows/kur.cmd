@echo off
rem Kelepir Radar installer for Windows: double-click this file.
rem Runs kur.ps1 next to it (PowerShell 5.1, no admin rights needed) and passes the arguments on,
rem e.g. "kur.cmd -Autostart" or "kur.cmd -Yes -NoStart".
title Kelepir Radar kurulum
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0kur.ps1" %*
echo.
pause
