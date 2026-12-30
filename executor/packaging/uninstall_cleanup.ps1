$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "AcquisitionVcatAgent" -Confirm:$false
& "$env:SystemRoot\System32\taskkill.exe" /F /IM AcquisitionAgent.exe /T 2>$null | Out-Null
Get-Process -Name "AcquisitionAgent" | Stop-Process -Force
Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%vcat_agent.py%' OR CommandLine LIKE '%start-agent.cmd%'" | ForEach-Object {
  Stop-Process -Id $_.ProcessId -Force
}
$stateDir = Join-Path $env:USERPROFILE ".acquisition-vcat-agent"
if (Test-Path $stateDir) {
  Remove-Item -Path $stateDir -Recurse -Force
}
@("ACQ_VCAT_AGENT_HOME", "ACQ_VCAT_AGENT_BIN", "ACQ_VCAT_AGENT_PYTHON", "VCAT_SERVER_URL") | ForEach-Object {
  [Environment]::SetEnvironmentVariable($_, $null, "User")
}
exit 0
