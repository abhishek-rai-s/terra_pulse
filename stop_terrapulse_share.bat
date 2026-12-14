@echo off
rem Stops the services and tunnel started by start_terrapulse_share.bat. Your normal local TerraPulse is not touched.
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\share.ps1" stop
echo.
pause
