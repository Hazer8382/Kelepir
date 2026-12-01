@echo off
rem Kelepir Radar launcher: starts the local panel (http://127.0.0.1:8765) and opens the browser.
rem Restarts the app automatically after a crash. Close this window (or press Ctrl+C) to stop it.
cd /d "%~dp0"
title Kelepir Radar
set "OPEN="

:loop
rem If a panel already answers on the port, do not start a second copy; just open the browser.
curl.exe -s -o nul -m 3 http://127.0.0.1:8765/saglik
if %ERRORLEVEL%==0 (
  echo Kelepir Radar zaten calisiyor: http://127.0.0.1:8765
  start "" http://127.0.0.1:8765/
  goto end
)

".venv\Scripts\python.exe" -m kelepir panel %OPEN%
set "CODE=%ERRORLEVEL%"
if "%CODE%"=="0" goto end
if "%CODE%"=="130" goto end

echo.
echo Kelepir Radar beklenmedik sekilde durdu (kod %CODE%). 30 sn sonra yeniden baslatiliyor...
echo Tamamen kapatmak icin bu pencereyi kapatin.
set "OPEN=--no-browser"
timeout /t 30 /nobreak >nul
goto loop

:end
echo.
echo Kelepir Radar durdu.
pause
