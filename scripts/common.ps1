$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Root ".venv"
$Py   = Join-Path $Venv "Scripts\python.exe"
function Require-Venv { if (-not (Test-Path $Py)) { throw "Virtual environment missing. Run scripts\setup.ps1 first." } }
# PostgreSQL/PostGIS, QGIS etc. set global PROJ/GDAL data paths that break rasterio/pyproj ("EPSG code is unknown").
# Cleared for this process only; machine settings are untouched.
foreach ($v in "PROJ_LIB","PROJ_DATA","GDAL_DATA") { if (Test-Path "Env:$v") { Remove-Item "Env:$v" } }
function Backend-Env { Require-Venv; $env:PYTHONPATH = Join-Path $Root "backend"; $env:PYTHONUNBUFFERED = "1" }   # unbuffered: progress lines appear immediately
# Streams output to the console and returns ONLY the exit code.
function Py-Run([string[]]$a) { Backend-Env; & $Py @a | Out-Host; return [int]$LASTEXITCODE }
