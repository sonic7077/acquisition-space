$ErrorActionPreference = "Stop"

# Build fixed Windows x64 graphical installer (.exe) for AcquisitionAgent.
# Optional future signing env vars: WIN_SIGN_PFX, WIN_SIGN_PASS, WIN_TIMESTAMP_URL

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = (Resolve-Path (Join-Path $ScriptDir "..\..")).Path
$ExecutorDir = Join-Path $RootDir "executor"
$OutDir = if ($env:OUT_DIR) { $env:OUT_DIR } else { Join-Path $RootDir ".data\agent-installers" }
$BuildDir = Join-Path $ScriptDir ".build-windows"
$VenvDir = Join-Path $BuildDir "venv"

New-Item -ItemType Directory -Force -Path $BuildDir, $OutDir | Out-Null

$AgentVer = (Select-String -Path (Join-Path $ExecutorDir "vcat_agent.py") -Pattern '^AGENT_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1).Matches.Groups[1].Value
if (-not $AgentVer) { $AgentVer = "3.1.0" }

Write-Host "[1/4] 准备 Windows 打包环境 (v$AgentVer)..."
if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
  python -m venv $VenvDir
}
$PyBin = Join-Path $VenvDir "Scripts\python.exe"
& $PyBin -m pip install --quiet --upgrade pip
& $PyBin -m pip install --quiet -r (Join-Path $ScriptDir "requirements-desktop.txt")

Write-Host "[2/4] 使用 PyInstaller 构建无黑框托盘应用..."
$DistDir = Join-Path $BuildDir "dist"
$WorkDir = Join-Path $BuildDir "work"
if (Test-Path $DistDir) { Remove-Item -Recurse -Force $DistDir }
if (Test-Path $WorkDir) { Remove-Item -Recurse -Force $WorkDir }

& $PyBin -m PyInstaller `
  --noconfirm `
  --clean `
  --windowed `
  --noconsole `
  --name "AcquisitionAgent" `
  --paths $ExecutorDir `
  --add-data "$(Join-Path $ExecutorDir 'vcat_agent.py');." `
  --add-data "$(Join-Path $ExecutorDir 'workbuddy_bridge.py');." `
  --add-data "$(Join-Path $ExecutorDir 'skill_runtime.py');." `
  --hidden-import "shell_supervisor" `
  --hidden-import "vcat_agent" `
  --hidden-import "workbuddy_bridge" `
  --hidden-import "skill_runtime" `
  --hidden-import "pystray._win32" `
  --distpath $DistDir `
  --workpath $WorkDir `
  --specpath $BuildDir `
  (Join-Path $ExecutorDir "desktop_app.py")
if ($LASTEXITCODE -ne 0) {
  throw "PyInstaller 打包失败，退出码: $LASTEXITCODE"
}

Write-Host "[2.5/4] 对构建产出的 AcquisitionAgent.exe 执行 Windows 真机冒烟门禁 (--smoke-test)..."
$BuiltExe = Join-Path $DistDir "AcquisitionAgent\AcquisitionAgent.exe"
$SmokeReport = Join-Path $BuildDir "smoke_report.json"
if (Test-Path $SmokeReport) { Remove-Item -Force $SmokeReport }
$SmokeProc = Start-Process -FilePath $BuiltExe -ArgumentList @("--smoke-test", "--smoke-report=$SmokeReport") -PassThru -Wait
if ($SmokeProc.ExitCode -ne 0) {
  if (Test-Path $SmokeReport) { Get-Content $SmokeReport | Write-Host }
  throw "Windows 真机冒烟门禁失败（退出码 $($SmokeProc.ExitCode)），已阻断安装包发布！"
}
if (-not (Test-Path $SmokeReport)) {
  throw "Windows 真机冒烟门禁未生成 smoke_report.json，已阻断安装包发布！"
}
$SmokeJson = Get-Content $SmokeReport -Raw | ConvertFrom-Json
if (-not $SmokeJson.ok) {
  Get-Content $SmokeReport | Write-Host
  throw "Windows 真机冒烟门禁校验未通过: $($SmokeJson.error)"
}
Write-Host "Windows 真机冒烟门禁通过: modules=$($SmokeJson.checks.modules), gateway=$($SmokeJson.checks.gateway_health), pystray_menu=$($SmokeJson.checks.pystray_menu)"

Write-Host "[3/4] 使用 Inno Setup 编译免管理员安装器 (.exe)..."
$Iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $Iscc) {
  foreach ($cand in @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
  )) {
    if (Test-Path $cand) { $Iscc = $cand; break }
  }
}
if (-not $Iscc) {
  throw "未找到 Inno Setup 6 (ISCC.exe)，请先安装 Inno Setup 6 后重试。"
}

& $Iscc "/DAppVersion=$AgentVer" "/O$OutDir" (Join-Path $ScriptDir "installer.iss")
if ($LASTEXITCODE -ne 0) {
  throw "Inno Setup (ISCC.exe) 编译失败，退出码: $LASTEXITCODE"
}

$SetupExe = Join-Path $OutDir "AcquisitionAgent-Windows-x64-Setup.exe"
if ($env:WIN_SIGN_PFX -and (Test-Path $env:WIN_SIGN_PFX)) {
  Write-Host "[3.5/4] 对安装器执行 Authenticode 代码签名..."
  $TsUrl = if ($env:WIN_TIMESTAMP_URL) { $env:WIN_TIMESTAMP_URL } else { "http://timestamp.digicert.com" }
  signtool sign /fd SHA256 /f $env:WIN_SIGN_PFX /p $env:WIN_SIGN_PASS /tr $TsUrl /td SHA256 $SetupExe
}

Write-Host "[4/4] 写入 manifest.json 与 SHA-256..."
$Sha = (Get-FileHash -Path $SetupExe -Algorithm SHA256).Hash.ToLower()
$Size = (Get-Item $SetupExe).Length
$ManifestPath = Join-Path $OutDir "manifest.json"
$Manifest = @{ version = $AgentVer; installers = @{} }
if (Test-Path $ManifestPath) {
  try {
    $Parsed = Get-Content $ManifestPath -Raw | ConvertFrom-Json -AsHashtable
    if ($Parsed) { $Manifest = $Parsed }
  } catch {}
}
if (-not $Manifest.ContainsKey("installers")) { $Manifest["installers"] = @{} }
$Manifest["installers"]["windows_x64"] = @{
  filename = "AcquisitionAgent-Windows-x64-Setup.exe"
  version = $AgentVer
  size_bytes = $Size
  sha256 = $Sha
}
$Manifest | ConvertTo-Json -Depth 6 | Set-Content -Path $ManifestPath -Encoding UTF8
Write-Host "构建完成: $SetupExe ($Size bytes, sha256=$Sha)"
