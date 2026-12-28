<#
.SYNOPSIS
  启动 TAgent 客服 Agent 本地服务。

.DESCRIPTION
  首次运行会自动创建 .venv 并安装 requirements.txt 依赖；依赖变化时会自动重新安装。
  启动后：
    用户对话页面  http://127.0.0.1:8010/chat
    管理后台      http://127.0.0.1:8010/admin
    API 文档      http://127.0.0.1:8010/docs

.EXAMPLE
  .\start.ps1
  .\start.ps1 -Port 8011
  .\start.ps1 -Reinstall

.NOTES
  若 PowerShell 提示“禁止运行脚本”，请改用：
    powershell -ExecutionPolicy Bypass -File .\start.ps1
#>
param(
  [string]$BindHost = $(if ($env:TAGENT_HOST) { $env:TAGENT_HOST } else { "127.0.0.1" }),
  [int]$Port = $(if ($env:TAGENT_PORT) { [int]$env:TAGENT_PORT } else { 8010 }),
  [switch]$Reinstall
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $root

$venv = Join-Path $root ".venv"
$py = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $py)) {
  Write-Host "[TAgent] 未找到虚拟环境，正在创建 .venv ..." -ForegroundColor Cyan
  $base = Get-Command python -ErrorAction SilentlyContinue
  if (-not $base) { throw "未找到 python，请先安装 Python 3.11+ 并加入 PATH。" }
  & $base.Source -m venv $venv
  if ($LASTEXITCODE -ne 0) { throw "创建虚拟环境失败" }
}

$reqFile = Join-Path $root "requirements.txt"
$reqHash = (Get-FileHash -LiteralPath $reqFile -Algorithm SHA1).Hash
$marker = Join-Path $venv ".deps.sha1"
$installed = ""
if (Test-Path -LiteralPath $marker) {
  $installed = (Get-Content -LiteralPath $marker -ErrorAction SilentlyContinue | Select-Object -First 1)
}
if ($Reinstall -or $installed -ne $reqHash) {
  Write-Host "[TAgent] 安装依赖（requirements.txt）..." -ForegroundColor Cyan
  & $py -m pip install --disable-pip-version-check -q -r $reqFile
  if ($LASTEXITCODE -ne 0) { throw "依赖安装失败，请检查网络或 pip 源后重试。" }
  Set-Content -LiteralPath $marker -Value $reqHash -Encoding ASCII
}

$busy = $null
try {
  $busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
} catch { }
if ($busy) {
  Write-Host "[TAgent] 端口 $Port 已被占用，请换一个端口，例如：.\start.ps1 -Port 8011" -ForegroundColor Yellow
  exit 1
}

Write-Host ""
Write-Host "  TAgent 客服 Agent 已启动" -ForegroundColor Green
Write-Host "  用户对话页面  http://${BindHost}:${Port}/chat"
Write-Host "  管理后台      http://${BindHost}:${Port}/admin"
Write-Host "  接口文档      http://${BindHost}:${Port}/docs"
Write-Host "  按 Ctrl+C 停止服务"
Write-Host ""

& $py -m uvicorn tagent.api:app --host $BindHost --port $Port