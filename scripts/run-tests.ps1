. "$PSScriptRoot\common.ps1"; Backend-Env
Push-Location (Join-Path $Root "backend"); & $Py -m pytest -q; $a = $LASTEXITCODE; Pop-Location
Push-Location (Join-Path $Root "frontend"); npm run typecheck; $b = $LASTEXITCODE; npm test; $c = $LASTEXITCODE; Pop-Location
if ($a -or $b -or $c) { Write-Host "FAILED (backend=$a typecheck=$b frontend=$c)"; exit 1 } else { Write-Host "All tests passed." }
