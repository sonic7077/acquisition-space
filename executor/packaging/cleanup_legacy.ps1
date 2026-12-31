$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "AcquisitionVcatAgent" -Confirm:$false
Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%.acquisition-vcat-agent\app\vcat_agent.py%' OR CommandLine LIKE '%.acquisition-vcat-agent\start-agent.cmd%'" | ForEach-Object {
  Stop-Process -Id $_.ProcessId -Force
}
exit 0
