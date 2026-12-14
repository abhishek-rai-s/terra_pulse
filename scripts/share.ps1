<#
  Share a locally running TerraPulse through a Cloudflare quick tunnel.

    share.ps1 start [-Rebuild] [-NoTunnel] [-Detach]
    share.ps1 stop
    share.ps1 status

  One public entry point: the tunnel forwards to the FastAPI server, which serves the built UI at "/"
  and the API at "/api/*". Public mode (access code, hidden docs, admin-only routes) is enabled only for
  the API process started here; the normal local workflow is unaffected.
#>
param(
  [Parameter(Position = 0)][ValidateSet("start", "stop", "status")][string]$Action = "start",
  [switch]$Rebuild,
  [switch]$NoTunnel,
  [switch]$Detach
)
. "$PSScriptRoot\common.ps1"
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$ShareDir = Join-Path $Root ".share"
$LogDir = Join-Path $ShareDir "logs"
$StateFile = Join-Path $ShareDir "state.json"
$Port = if ($env:TERRAPULSE_SHARE_PORT) { [int]$env:TERRAPULSE_SHARE_PORT } else { 8787 }
$Local = "http://127.0.0.1:$Port"

function Say([string]$m, [string]$c = "Gray") { Write-Host $m -ForegroundColor $c }
function Fail([string]$m) {
  Write-Host ""; Write-Host "ERROR: $m" -ForegroundColor Red; Write-Host ""
  if ($script:CleanupOnFail) { Stop-Shared }
  exit 1
}

function Get-State {
  if (Test-Path $StateFile) { try { return Get-Content $StateFile -Raw | ConvertFrom-Json } catch { } }
  return [pscustomobject]@{ api_pid = 0; worker_pid = 0; tunnel_pid = 0; url = "" }
}
function Save-State($s) { New-Item -ItemType Directory -Force -Path $ShareDir | Out-Null; $s | ConvertTo-Json | Set-Content -Path $StateFile -Encoding UTF8 }

function Test-Owned([int]$ProcId, [string]$NamePattern) {
  if ($ProcId -le 0) { return $false }
  $p = Get-Process -Id $ProcId -ErrorAction SilentlyContinue
  return [bool]($p -and $p.ProcessName -match $NamePattern)
}
function Stop-Tree([int]$ProcId) {
  foreach ($child in @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$ProcId" -ErrorAction SilentlyContinue)) { Stop-Tree ([int]$child.ProcessId) }
  Stop-Process -Id $ProcId -Force -ErrorAction SilentlyContinue
}
function Test-PortListening([int]$p) { return [bool](Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue) }
function Test-WorkerRunning {
  $hit = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match "terrapulse\.worker" }
  return [bool]$hit
}
function Find-Cloudflared {
  $cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  foreach ($dir in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, "$env:LOCALAPPDATA\Microsoft\WinGet\Links")) {
    if (-not $dir) { continue }
    $c = Get-ChildItem -Path $dir -Filter cloudflared.exe -Recurse -Depth 2 -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) { return $c.FullName }
  }
  return $null
}
function Get-HttpStatus([string]$Url, [string]$Code) {
  try {
    $h = @{}
    if ($Code) { $h["Authorization"] = "Basic " + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("viewer:$Code")) }
    return [int](Invoke-WebRequest -Uri $Url -Headers $h -UseBasicParsing -TimeoutSec 10).StatusCode
  } catch {
    $r = $_.Exception.Response
    if ($r) { return [int]$r.StatusCode }
    return 0
  }
}
function Wait-Status([string]$Url, [string]$Code, [int]$Expect, [int]$Seconds) {
  $deadline = (Get-Date).AddSeconds($Seconds)
  do { if ((Get-HttpStatus $Url $Code) -eq $Expect) { return $true }; Start-Sleep -Seconds 1 } while ((Get-Date) -lt $deadline)
  return $false
}
function Get-Secret([string]$Name, [string]$EnvName) {
  $fromEnv = [Environment]::GetEnvironmentVariable($EnvName)
  if ($fromEnv) { return $fromEnv }
  $file = Join-Path $ShareDir $Name
  if (Test-Path $file) { $v = (Get-Content $file -Raw).Trim(); if ($v.Length -ge 8) { return $v } }
  $alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
  $bytes = New-Object byte[] 20
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  $v = -join ($bytes | ForEach-Object { $alphabet[$_ % $alphabet.Length] })
  New-Item -ItemType Directory -Force -Path $ShareDir | Out-Null
  Set-Content -Path $file -Value $v -Encoding ASCII
  return $v
}
function Show-LogTail([string]$Path) {
  if (Test-Path $Path) { Say "--- last lines of $Path" "Yellow"; Get-Content $Path -Tail 15 | ForEach-Object { Say "    $_" "Yellow" } }
}
function Stop-Shared {
  $s = Get-State; $stopped = @()
  foreach ($item in @(@("tunnel_pid", "cloudflared", "tunnel"), @("api_pid", "python", "API"), @("worker_pid", "python", "worker"))) {
    $procId = [int]$s.($item[0])
    if (Test-Owned $procId $item[1]) { Stop-Tree $procId; $stopped += $item[2] }
  }
  if (Test-Path $StateFile) { Remove-Item $StateFile -Force }
  if ($stopped.Count) { Say "Stopped: $($stopped -join ', '). Public access is off." "Green" } else { Say "Nothing started by the share script was running." "Yellow" }
}

if ($Action -eq "stop") { Stop-Shared; exit 0 }

if ($Action -eq "status") {
  $s = Get-State
  Say "TerraPulse sharing status" "Cyan"
  Say ("  API    : " + $(if (Test-Owned ([int]$s.api_pid) "python") { "running (pid $($s.api_pid)) on $Local" } else { "not running" }))
  Say ("  Worker : " + $(if (Test-WorkerRunning) { "running" } else { "not running" }))
  Say ("  Tunnel : " + $(if (Test-Owned ([int]$s.tunnel_pid) "cloudflared") { "running (pid $($s.tunnel_pid))  $($s.url)" } else { "not running" }))
  exit 0
}

# ------------------------------------------------------------------ start
Say "TerraPulse public sharing" "Cyan"
Require-Venv
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$cloudflared = $null
if (-not $NoTunnel) {
  $cloudflared = Find-Cloudflared
  if (-not $cloudflared) {
    Fail ("cloudflared is not installed.`n  Install it once with:   winget install --id Cloudflare.cloudflared`n  Then close and reopen this window and run the script again.`n  (No Cloudflare account is needed for the quick tunnel used here.)")
  }
  Say "  cloudflared : $cloudflared" "DarkGray"
}

$state = Get-State
$script:CleanupOnFail = $true

try {
  # Frontend build (served by FastAPI; the Vite dev server is never exposed).
  $dist = Join-Path $Root "frontend\dist\index.html"
  $sources = @(Get-ChildItem (Join-Path $Root "frontend\src") -Recurse -File) + @(Get-Item (Join-Path $Root "frontend\index.html"), (Join-Path $Root "frontend\package.json"), (Join-Path $Root "frontend\vite.config.ts"))
  $newest = ($sources | Sort-Object LastWriteTime -Descending | Select-Object -First 1).LastWriteTime
  if ($Rebuild -or -not (Test-Path $dist) -or (Get-Item $dist).LastWriteTime -lt $newest) {
    Say "Building the frontend (first run or sources changed)..." "Yellow"
    Push-Location (Join-Path $Root "frontend")
    try { & npm run build | Out-Host; $rc = $LASTEXITCODE } finally { Pop-Location }
    if ($rc -ne 0) { Fail "Frontend build failed. Fix the errors above, then run the script again." }
  }

  # Background worker: reuse one that is already running instead of starting a duplicate.
  if (Test-WorkerRunning) { Say "  worker      : already running (reused)" "DarkGray" }
  else {
    Backend-Env
    $w = Start-Process -FilePath $Py -ArgumentList @("-m", "terrapulse.worker") -WorkingDirectory $Root -WindowStyle Hidden -PassThru `
      -RedirectStandardOutput (Join-Path $LogDir "worker.out.log") -RedirectStandardError (Join-Path $LogDir "worker.err.log")
    $state.worker_pid = $w.Id; Save-State $state
    Say "  worker      : started (pid $($w.Id))" "DarkGray"
  }

  # API + UI in public mode on a dedicated port, bound to loopback only.
  $code = Get-Secret "access-code.txt" "TERRAPULSE_ACCESS_CODE"
  $admin = Get-Secret "admin-code.txt" "TERRAPULSE_ADMIN_CODE"
  if (Test-Owned ([int]$state.api_pid) "python") {
    Say "  API         : already running from a previous start (pid $($state.api_pid), reused)" "DarkGray"
    # A reused API keeps the access code it started with; ours is read from the same file/env, so they match.
  } else {
    if (Test-PortListening $Port) { Fail "Port $Port is already in use by another program. Free it or set TERRAPULSE_SHARE_PORT to a different port." }
    Backend-Env
    $env:TERRAPULSE_PUBLIC_MODE = "1"; $env:TERRAPULSE_ACCESS_CODE = $code; $env:TERRAPULSE_ADMIN_CODE = $admin
    try {
      $a = Start-Process -FilePath $Py -ArgumentList @("-m", "terrapulse.serve", "--with-frontend", "--port", "$Port") -WorkingDirectory $Root -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir "api.out.log") -RedirectStandardError (Join-Path $LogDir "api.err.log")
    } finally { Remove-Item Env:TERRAPULSE_PUBLIC_MODE, Env:TERRAPULSE_ACCESS_CODE, Env:TERRAPULSE_ADMIN_CODE -ErrorAction SilentlyContinue }
    $state.api_pid = $a.Id; Save-State $state
    Say "  API         : starting on $Local (pid $($a.Id))..." "DarkGray"
  }
  if (-not (Wait-Status "$Local/api/health" $code 200 90)) {
    Show-LogTail (Join-Path $LogDir "api.err.log")
    Fail "The API did not become healthy at $Local. See the log lines above and $LogDir."
  }
  $noAuth = Get-HttpStatus "$Local/api/health" ""
  if ($noAuth -ne 401) { Fail "Safety check failed: the API answered $noAuth without an access code (expected 401). Not publishing." }
  if ((Get-HttpStatus "$Local/" $code) -ne 200) { Fail "The frontend is not being served at $Local/. Run with -Rebuild and check $LogDir\api.err.log." }

  # Tunnel
  $url = ""
  if ($NoTunnel) { Say "  tunnel      : skipped (-NoTunnel)" "Yellow" }
  elseif ((Test-Owned ([int]$state.tunnel_pid) "cloudflared") -and $state.url) { $url = $state.url; Say "  tunnel      : already running (reused)" "DarkGray" }
  else {
    $tunLog = Join-Path $LogDir "tunnel.err.log"
    $t = Start-Process -FilePath $cloudflared -ArgumentList @("tunnel", "--no-autoupdate", "--url", $Local) -WindowStyle Hidden -PassThru `
      -RedirectStandardOutput (Join-Path $LogDir "tunnel.out.log") -RedirectStandardError $tunLog
    $state.tunnel_pid = $t.Id; Save-State $state
    Say "  tunnel      : connecting (pid $($t.Id))..." "DarkGray"
    $deadline = (Get-Date).AddSeconds(60)
    while (-not $url -and (Get-Date) -lt $deadline) {
      Start-Sleep -Milliseconds 700
      if ($t.HasExited) { Show-LogTail $tunLog; Fail "cloudflared exited unexpectedly (code $($t.ExitCode)). If you have ~\.cloudflared\config.yml, rename it: it disables quick tunnels." }
      try {
        $found = [regex]::Matches((Get-Content $tunLog -Raw -ErrorAction Stop), "https://[a-z0-9-]+\.trycloudflare\.com") | Where-Object { $_.Value -ne "https://api.trycloudflare.com" } | Select-Object -First 1
        if ($found) { $url = $found.Value }
      } catch { }
    }
    if (-not $url) { Show-LogTail $tunLog; Fail "No public URL was issued within 60 seconds. Check your internet connection and $tunLog." }
    $state.url = $url; Save-State $state
  }

  $publicOk = $false
  if ($url) {
    Say "  checking the public URL (DNS can take a few seconds)..." "DarkGray"
    $publicOk = (Wait-Status "$url/api/health" "" 401 45) -and (Wait-Status "$url/api/health" $code 200 15)
  }

  Write-Host ""
  Say "================ TerraPulse is ready ================" "Green"
  if ($url) {
    Say "  Public URL  : $url" "White"
    if ($publicOk) { Say "  Public check: OK (login required, API reachable)" "Green" } else { Say "  Public check: could not confirm yet - the link may still be propagating. Try it in a minute." "Yellow" }
  }
  Say "  Access code : $code" "White"
  Say "                (viewers: any username, this code as the password)"
  Say "  Local       : $Local (also asks for the code)"
  Say "  Admin code  : stored in $ShareDir\admin-code.txt (never share it)"
  Say "  Logs        : $LogDir"
  Write-Host ""
  Say "The link works only while this computer, TerraPulse and the tunnel keep running." "Yellow"

  if ($Detach) { Say "Running in the background. Run stop_terrapulse_share.bat to stop sharing." "Cyan"; exit 0 }
  Say "Press ENTER here to stop sharing. (Closing this window instead leaves it running;" "Cyan"
  Say "use stop_terrapulse_share.bat later.)" "Cyan"
  [void](Read-Host)
  Stop-Shared
}
catch {
  Write-Host ""; Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
  Stop-Shared
  exit 1
}
