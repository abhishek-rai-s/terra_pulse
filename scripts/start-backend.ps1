. "$PSScriptRoot\common.ps1"; Backend-Env
$worker = Start-Process -FilePath $Py -ArgumentList @("-m", "terrapulse.worker") -WorkingDirectory $Root -WindowStyle Hidden -PassThru
try { & $Py -m terrapulse.serve; exit [int]$LASTEXITCODE }
finally { if ($worker -and -not $worker.HasExited) { Stop-Process -Id $worker.Id -ErrorAction SilentlyContinue } }
