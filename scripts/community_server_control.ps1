param(
  [ValidateSet('check','stop')][string]$Action,
  [int]$Port = 8030,
  [string]$ProjectDir
)
$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($ProjectDir)) { throw 'ProjectDir is required.' }
$ProjectDir = $ProjectDir.Trim().Trim('"').TrimEnd([char[]]@('\','/'))
$root = [IO.Path]::GetFullPath($ProjectDir).TrimEnd('\') + '\'

function Get-CommunityProcesses {
  @(Get-CimInstance Win32_Process | Where-Object {
    $_.ExecutablePath -and $_.CommandLine -and
    $_.ExecutablePath.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) -and
    $_.CommandLine -match 'uvicorn' -and
    $_.CommandLine -match 'app[.]community_main:app' -and
    $_.CommandLine -match ('(?:^|\s)--port\s+' + $Port + '(?:\s|$)')
  })
}
function Get-Listeners {
  @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}
if ($Action -eq 'check') {
  $listeners = Get-Listeners
  if ($listeners.Count -gt 0) {
    $matches = @(Get-CommunityProcesses)
    if ($matches.Count -gt 0) {
      Write-Host "Community appears to be running on port $Port. No duplicate started."
    } else {
      Write-Host "Port $Port is in use by another or unrecognized process. No duplicate started."
    }
    exit 1
  }
  exit 0
}
$matches = @(Get-CommunityProcesses)
if ($matches.Count -eq 0) {
  Write-Host 'No matching Community Uvicorn process found. No unrelated process stopped.'
  if ((Get-Listeners).Count -gt 0) { exit 1 }
  exit 0
}
# Stop only top-level matched processes. /T handles children; a disappearing PID is not a failure.
$ids = @($matches | ForEach-Object { [int]$_.ProcessId })
$roots = @($matches | Where-Object { $ids -notcontains [int]$_.ParentProcessId })
foreach ($proc in $roots) {
  $pidToStop = [int]$proc.ProcessId
  if (Get-Process -Id $pidToStop -ErrorAction SilentlyContinue) {
    Write-Host "Stopping Community process tree PID $pidToStop"
    & taskkill.exe /PID $pidToStop /T /F 2>&1 | Out-Host
  }
}
for ($i = 0; $i -lt 20; $i++) {
  Start-Sleep -Milliseconds 250
  if (@(Get-CommunityProcesses).Count -eq 0 -and @(Get-Listeners).Count -eq 0) {
    Write-Host "Community stopped; port $Port is free."
    exit 0
  }
}
if (@(Get-CommunityProcesses).Count -eq 0 -and @(Get-Listeners).Count -eq 0) { exit 0 }
Write-Error "Community shutdown could not be confirmed. Port $Port may still be occupied."
exit 1
