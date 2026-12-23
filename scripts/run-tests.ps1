# Runs the backend and frontend tests. -Postgres runs the backend tests against PostgreSQL instead of SQLite,
# using TERRAPULSE_TEST_DATABASE_URL from the environment or .env (a direct, non-pooled URL of a database you can
# scratch, such as a Neon dev branch; the tests work in a throwaway schema and drop it afterwards).
param([switch]$Postgres)
. "$PSScriptRoot\common.ps1"; Backend-Env
if ($Postgres -and -not $env:TERRAPULSE_TEST_DATABASE_URL) {
    $line = Get-Content (Join-Path $Root ".env") -ErrorAction SilentlyContinue | Where-Object { $_ -match '^TERRAPULSE_TEST_DATABASE_URL=' } | Select-Object -First 1
    if (-not $line) { throw "-Postgres needs TERRAPULSE_TEST_DATABASE_URL in the environment or .env" }
    $env:TERRAPULSE_TEST_DATABASE_URL = $line.Substring($line.IndexOf('=') + 1).Trim()
}
if (-not $Postgres) { Remove-Item Env:TERRAPULSE_TEST_DATABASE_URL -ErrorAction SilentlyContinue }
Push-Location (Join-Path $Root "backend"); & $Py -m pytest -q; $a = $LASTEXITCODE; Pop-Location
Push-Location (Join-Path $Root "frontend"); npm run typecheck; $b = $LASTEXITCODE; npm test; $c = $LASTEXITCODE; Pop-Location
if ($a -or $b -or $c) { Write-Host "FAILED (backend=$a typecheck=$b frontend=$c)"; exit 1 } else { Write-Host "All tests passed." }
