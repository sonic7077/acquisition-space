$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "AcquisitionVcatAgent" -Confirm:$false
Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%vcat_agent.py%' OR CommandLine LIKE '%start-agent.cmd%'" | ForEach-Object {
  Stop-Process -Id $_.ProcessId -Force
}
exit 0
