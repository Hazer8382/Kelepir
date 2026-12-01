@echo off
rem Kelepir Radar (server mode): sends Chrome-extension captures and files dropped into
rem Downloads\Kelepir\gelen to the server VM every minute. Close this window to stop it.
cd /d "%~dp0"
title Kelepir Senkron
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\windows\sync-captures.ps1" -Loop
echo.
echo Kelepir Senkron durdu.
pause
