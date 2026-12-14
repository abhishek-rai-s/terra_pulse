# Builds the frontend and serves UI + API from one port (host/port from config\settings.toml).
. "$PSScriptRoot\common.ps1"; Require-Venv
Push-Location (Join-Path $Root "frontend"); npm run build; if ($LASTEXITCODE) { throw "frontend build failed" }; Pop-Location
Backend-Env
$worker = Start-Process -FilePath $Py -ArgumentList @("-m", "terrapulse.worker") -WorkingDirectory $Root -WindowStyle Hidden -PassThru
try { & $Py -m terrapulse.serve --with-frontend; exit [int]$LASTEXITCODE }
finally { if ($worker -and -not $worker.HasExited) { Stop-Process -Id $worker.Id -ErrorAction SilentlyContinue } }
