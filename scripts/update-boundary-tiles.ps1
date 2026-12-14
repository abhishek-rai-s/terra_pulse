# Builds or refreshes boundary vector tiles from data\Shapefiles\*.gpkg.
# Usage:
#   .\scripts\update-boundary-tiles.ps1 all
#   .\scripts\update-boundary-tiles.ps1 villages
#   .\scripts\update-boundary-tiles.ps1 states districts
#   .\scripts\update-boundary-tiles.ps1 villages -Force
# Layers: country, states, districts, subdistricts, villages (or 'all').
param(
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Layers,
    [switch]$Force
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

& $python -c "import geopandas, pyogrio, pyarrow, pmtiles" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $python -m pip install "geopandas>=1.1,<2" "pyogrio>=0.13,<1" "pyarrow>=17" "pmtiles>=3.8,<4"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$arguments = @($Layers | Where-Object { $_ })
if ($Force) { $arguments += "--force" }
& $python (Join-Path $PSScriptRoot "build_boundary_tiles.py") @arguments
exit $LASTEXITCODE
