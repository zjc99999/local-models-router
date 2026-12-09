# LMR 启动脚本 (Windows PowerShell)
# 用法: .\scripts\start.ps1 [-Port 8080] [-Lan] [-NoBrowser]
param(
  [int]$Port = 8080,
  [switch]$Lan,
  [switch]$NoBrowser
)
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
  $py = Get-Command python -ErrorAction SilentlyContinue
  if (-not $py) { Write-Error "找不到 Python，请先安装 Python 3.9+ 并加入 PATH。"; exit 1 }
  $cmd = @("-m", "lmr")
  if ($NoBrowser) { $cmd += "serve-headless" } else { $cmd += "serve" }
  $cmd += @("--port", "$Port")
  if ($Lan) { $cmd += @("--host", "0.0.0.0") }
  Write-Host "LMR 目录: $root"
  & python @cmd
} finally {
  Pop-Location
}
