param(
  [Parameter(Position=0, Mandatory=$true)]
  [ValidateSet("list", "cancel", "cancel-all")]
  [string]$Action,
  [Parameter(Position=1)]
  [string]$JobId
)
. "$PSScriptRoot\common.ps1"
Backend-Env
if ($Action -eq "cancel" -and [string]::IsNullOrWhiteSpace($JobId)) {
  throw "Usage: .\scripts\jobs.ps1 cancel <job-id> (get IDs with .\scripts\jobs.ps1 list)"
}
if ($Action -ne "cancel" -and $JobId) { throw "A job ID is only accepted with the cancel action." }
if ($Action -eq "cancel") { & $Py -m terrapulse.jobs cancel $JobId }
else { & $Py -m terrapulse.jobs $Action }
exit [int]$LASTEXITCODE
