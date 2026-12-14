@echo off
rem Starts the TerraPulse backend and frontend (dev mode), each in its own window,
rem then opens the app in the browser. Close the two windows to stop them.
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo The .venv folder is missing. Run scripts\setup.ps1 once first.
    pause
    exit /b 1
)

start "TerraPulse Backend" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "scripts\start-backend.ps1"
start "TerraPulse Frontend" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "scripts\start-frontend.ps1"

echo Waiting for the frontend to come up...
powershell -NoProfile -Command "$t=(Get-Date).AddSeconds(60); while((Get-Date) -lt $t){ try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 http://127.0.0.1:5173 | Out-Null; exit 0 } catch { Start-Sleep -Milliseconds 700 } }; exit 1"
start "" http://127.0.0.1:5173
exit /b 0
