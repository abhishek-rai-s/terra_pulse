# First-time setup. Safe to re-run: reuses .venv and node_modules, reinstalls only when requirements change. Never deletes data.
. "$PSScriptRoot\common.ps1"
$req = Join-Path $Root "backend\requirements-dev.txt"
if (-not (Test-Path $Py)) {
  $cmd = $null
  foreach ($c in @("py -3.12", "py -3.13", "py -3.14", "python")) { try { $v = Invoke-Expression "$c --version" 2>&1; if ($v -match "Python 3\.(12|13|14)") { $cmd = $c; break } } catch {} }
  if (-not $cmd) { throw "Python 3.12, 3.13 or 3.14 not found. Install from python.org (tick 'Add to PATH'), then re-run." }
  Write-Host "Creating virtual environment with: $cmd"; Invoke-Expression "$cmd -m venv `"$Venv`""
}
$hashFile = Join-Path $Venv ".req.hash"; $h = (Get-FileHash $req -Algorithm SHA256).Hash + (Get-FileHash (Join-Path $Root "backend\requirements.txt") -Algorithm SHA256).Hash
if (-not (Test-Path $hashFile) -or (Get-Content $hashFile) -ne $h) {
  & $Py -m pip install --upgrade pip; & $Py -m pip install -r $req; if ($LASTEXITCODE) { throw "pip install failed - see docs\troubleshooting.md" }
  Set-Content $hashFile $h } else { Write-Host "Python dependencies up to date." }
$fe = Join-Path $Root "frontend"
if (-not (Test-Path (Join-Path $fe "node_modules"))) { if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw "Node.js (LTS) not found. Install from nodejs.org." }
  Push-Location $fe; npm ci; Pop-Location } else { Write-Host "node_modules present." }
Backend-Env
& $Py -c "from terrapulse.settings import load; from terrapulse.db import DB; S=load().ensure_dirs(); DB(S.db_path); print('Settings OK. Data folder:', S.data_dir)"
if ($LASTEXITCODE) { throw "config\settings.toml problem (see message above)." }
Write-Host "`nSetup complete. Next:`n  1. scripts\run-tests.ps1`n  2. scripts\start-backend.ps1  +  scripts\start-frontend.ps1`n  3. Draw an India AOI and submit an analysis; the worker fills its cache on demand."
