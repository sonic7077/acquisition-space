$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "AcquisitionVcatAgent" -Confirm:$false
Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%.acquisition-vcat-agent\app\vcat_agent.py%' OR CommandLine LIKE '%.acquisition-vcat-agent\start-agent.cmd%'" | ForEach-Object {
  Stop-Process -Id $_.ProcessId -Force
}
# Clear legacy single-file hot-upgrade overlay on fresh/overwrite install (preserves credentials, profiles & plugins)
$LegacyRuntimeDir = Join-Path $env:USERPROFILE ".acquisition-vcat-agent\runtime"
if (Test-Path $LegacyRuntimeDir) {
  Remove-Item -Recurse -Force $LegacyRuntimeDir
}
exit 0
