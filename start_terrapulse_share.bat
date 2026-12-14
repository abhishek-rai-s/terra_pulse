@echo off
rem Shares the locally running TerraPulse through a Cloudflare quick tunnel (see README: "Sharing TerraPulse through a Public Link").
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\share.ps1" start %*
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo Sharing did not start (exit code %RC%).
pause
exit /b %RC%
