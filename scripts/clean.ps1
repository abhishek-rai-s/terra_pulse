# Removes caches, temporary files and build output (see backend\terrapulse\clean.py for the full list).
# Usage:
#   .\scripts\clean.ps1                      # safe default: code caches, build output, tmp, report-PDF cache
#   .\scripts\clean.ps1 --dry-run            # list only
#   .\scripts\clean.ps1 --exports --run-logs-older-than 30
. "$PSScriptRoot\common.ps1"; Backend-Env
& $Py -m terrapulse.clean @args
exit $LASTEXITCODE
