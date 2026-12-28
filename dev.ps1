# TAgent 本地服务管理：.\dev.ps1 start | stop | status | restart
#   页面/API  http://127.0.0.1:8010/chat 、/admin（uvicorn tagent.api:app，单进程无热重载）
#   日志写入 var\server.log / var\server.err.log；桌面快捷启动记录写在 var\launch.log
param([string]$Action = "status")

$Port = if ($env:TAGENT_PORT) { [int]$env:TAGENT_PORT } else { 8010 }
$BindHost = if ($env:TAGENT_HOST) { $env:TAGENT_HOST } else { "127.0.0.1" }
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $Root

function Get-ServerPid([int]$p) {
    $conn = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) { return $conn.OwningProcess }
    return $null
}

function Test-IsTagentProcess([int]$procId) {
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
    return [bool]($p -and $p.CommandLine -and $p.CommandLine -like '*tagent.api*')
}

function Clear-ProxyEnv {
    # 清掉进程里的代理环境变量再启动服务：本机代理常没运行；同名大小写变体
    # 并存时 Start-Process 会抛「已添加了具有相同键的项」。服务外部请求不依赖它们。
    foreach ($name in @('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
                        'ALL_PROXY', 'all_proxy')) {
        for ($i = 0; $i -lt 4; $i++) {
            $cur = [System.Environment]::GetEnvironmentVariable($name, 'Process')
            if ([string]::IsNullOrEmpty($cur)) { break }
            [System.Environment]::SetEnvironmentVariable($name, $null, 'Process')
        }
    }
}

switch ($Action.ToLower()) {
    "start" {
        $existing = Get-ServerPid $Port
        if ($existing) {
            if (Test-IsTagentProcess $existing) { Write-Host "TAgent 已在运行 (PID $existing)，端口 $Port" }
            else { Write-Host "端口 $Port 被其它进程占用 (PID $existing)，不是 TAgent，请先释放端口"; exit 1 }
            exit 0
        }
        $py = Join-Path $Root ".venv\Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $py)) {
            Write-Host "未找到虚拟环境 .venv，请先运行一次 .\start.ps1（会自动创建并安装依赖）"; exit 1
        }
        $varDir = Join-Path $Root "var"
        if (-not (Test-Path -LiteralPath $varDir)) { New-Item -ItemType Directory -Path $varDir -Force | Out-Null }
        Clear-ProxyEnv
        Start-Process -FilePath $py `
            -ArgumentList @('-m', 'uvicorn', 'tagent.api:app', '--host', $BindHost, '--port', "$Port") `
            -WorkingDirectory $Root -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $varDir "server.log") `
            -RedirectStandardError (Join-Path $varDir "server.err.log")
        $started = $null
        foreach ($i in 1..20) {
            Start-Sleep -Milliseconds 500
            $started = Get-ServerPid $Port
            if ($started) { break }
        }
        if ($started) { Write-Host "TAgent 已启动 (PID $started)，日志: var\server.log" }
        else { Write-Host "TAgent 启动失败，请查看 var\server.err.log"; exit 1 }
    }
    "stop" {
        $serverPid = Get-ServerPid $Port
        if (-not $serverPid) { Write-Host "TAgent 未在运行（端口 $Port）"; exit 0 }
        if (-not (Test-IsTagentProcess $serverPid)) {
            Write-Host "端口 $Port 的进程 PID $serverPid 不是 TAgent，已跳过停止"; exit 1
        }
        taskkill /F /T /PID $serverPid | Out-Null
        Write-Host "TAgent 已停止（PID $serverPid）"
    }
    "status" {
        $serverPid = Get-ServerPid $Port
        if ($serverPid) {
            $proc = Get-Process -Id $serverPid -ErrorAction SilentlyContinue
            $mem = if ($proc) { [math]::Round($proc.WorkingSet64 / 1MB) } else { 0 }
            $extra = ""
            try {
                $h = Invoke-RestMethod -Uri "http://${BindHost}:${Port}/api/health" -TimeoutSec 2
                $extra = "，mode=$($h.mode)，model=$($h.model)"
            } catch { }
            Write-Host "TAgent 运行中: PID $serverPid，端口 $Port，内存 ${mem} MB，日志 var\server.log$extra"
        } else {
            Write-Host "TAgent 未在运行（端口 $Port）"
        }
    }
    "restart" {
        & $PSCommandPath stop
        Start-Sleep -Milliseconds 800
        & $PSCommandPath start
    }
    default { Write-Host "用法: .\dev.ps1 start|stop|status|restart" }
}