param(
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 5173
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$BackendEnv = Join-Path $BackendDir ".env"
$FrontendVite = Join-Path $FrontendDir "node_modules\vite\bin\vite.js"

$BackendProcess = $null
$FrontendProcess = $null


function Get-RequiredCommand {
    param([string]$Name)

    $Command = Get-Command $Name -ErrorAction SilentlyContinue
    if (-not $Command) {
        throw "未找到命令 '$Name'，请先安装并加入 PATH。"
    }
    return $Command
}


function Assert-PortAvailable {
    param([int]$Port)

    $Listener = Get-NetTCPConnection `
        -LocalPort $Port `
        -State Listen `
        -ErrorAction SilentlyContinue

    if ($Listener) {
        $ProcessIds = (
            $Listener |
                Select-Object -ExpandProperty OwningProcess -Unique
        ) -join ", "
        throw "端口 $Port 已被占用，进程 PID：$ProcessIds"
    }
}


function Wait-HttpEndpoint {
    param(
        [string]$Url,
        [System.Diagnostics.Process]$Process,
        [int]$TimeoutSeconds = 30
    )

    $Deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $Deadline) {
        if ($Process.HasExited) {
            throw "进程已提前退出，退出码：$($Process.ExitCode)"
        }

        try {
            $Response = Invoke-WebRequest `
                -Uri $Url `
                -UseBasicParsing `
                -TimeoutSec 2 `
                -ErrorAction Stop
            if ($Response.StatusCode -ge 200 -and $Response.StatusCode -lt 500) {
                return
            }
        }
        catch {
            Start-Sleep -Milliseconds 500
        }
    }

    throw "等待服务超时：$Url"
}


function Stop-ProcessTree {
    param(
        [System.Diagnostics.Process]$Process,
        [string]$Name
    )

    if (-not $Process) {
        return
    }

    try {
        $Process.Refresh()
        if ($Process.HasExited) {
            return
        }

        Write-Host "正在停止 $Name，PID=$($Process.Id)..." -ForegroundColor Yellow
        $Taskkill = Join-Path $env:SystemRoot "System32\taskkill.exe"
        Start-Process `
            -FilePath $Taskkill `
            -ArgumentList @("/PID", $Process.Id, "/T", "/F") `
            -WindowStyle Hidden `
            -Wait
    }
    catch {
        Write-Warning "停止 $Name 时出现问题：$($_.Exception.Message)"
    }
}


Write-Host "Auto DeepSearch 开发环境检查" -ForegroundColor Cyan
Write-Host "仓库目录：$RepoRoot"

$UvCommand = Get-RequiredCommand "uv"
$NpmCommand = Get-RequiredCommand "npm"
$NodeCommand = Get-RequiredCommand "node"

if (-not (Test-Path -LiteralPath $BackendEnv)) {
    throw @"
缺少 backend/.env。

请先执行：
  Copy-Item backend/.env.example backend/.env

然后填写本地模型或 API 配置。
"@
}

if (-not (Test-Path -LiteralPath $FrontendVite)) {
    throw @"
前端依赖尚未安装。

请先执行：
  cd frontend
  npm ci
"@
}

Write-Host "检查后端依赖..." -ForegroundColor Cyan
Push-Location $BackendDir
try {
    & $UvCommand.Source run --no-sync python -B -c `
        "import fastapi, uvicorn, langgraph, hello_agents"
    if ($LASTEXITCODE -ne 0) {
        throw @"
后端依赖尚未同步。

请先执行：
  cd backend
  uv sync --all-groups
"@
    }
}
finally {
    Pop-Location
}

Assert-PortAvailable $BackendPort
Assert-PortAvailable $FrontendPort

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:VITE_API_BASE_URL = "http://127.0.0.1:$BackendPort"

try {
    Write-Host "启动 FastAPI..." -ForegroundColor Cyan
    $BackendProcess = Start-Process `
        -FilePath $UvCommand.Source `
        -ArgumentList @(
            "run",
            "--no-sync",
            "uvicorn",
            "src1.main:app",
            "--loop",
            "src1.asyncio_compat:create_selector_event_loop",
            "--host",
            "127.0.0.1",
            "--port",
            $BackendPort,
            "--reload"
        ) `
        -WorkingDirectory $BackendDir `
        -PassThru `
        -NoNewWindow

    Write-Host "启动 Vite..." -ForegroundColor Cyan
    $FrontendProcess = Start-Process `
        -FilePath $NodeCommand.Source `
        -ArgumentList @(
            "node_modules/vite/bin/vite.js",
            "--host",
            "127.0.0.1",
            "--port",
            $FrontendPort
        ) `
        -WorkingDirectory $FrontendDir `
        -PassThru `
        -NoNewWindow

    Wait-HttpEndpoint `
        -Url "http://127.0.0.1:$BackendPort/healthz" `
        -Process $BackendProcess
    Wait-HttpEndpoint `
        -Url "http://127.0.0.1:$FrontendPort" `
        -Process $FrontendProcess

    Write-Host ""
    Write-Host "开发环境启动成功" -ForegroundColor Green
    Write-Host "前端：http://127.0.0.1:$FrontendPort"
    Write-Host "后端：http://127.0.0.1:$BackendPort"
    Write-Host "文档：http://127.0.0.1:$BackendPort/docs"
    Write-Host ""
    Write-Host "按 Ctrl+C 停止前后端服务。" -ForegroundColor Yellow

    while ($true) {
        if ($BackendProcess.HasExited) {
            throw "FastAPI 已退出，退出码：$($BackendProcess.ExitCode)"
        }
        if ($FrontendProcess.HasExited) {
            throw "Vite 已退出，退出码：$($FrontendProcess.ExitCode)"
        }
        Start-Sleep -Seconds 1
    }
}
finally {
    Write-Host ""
    Stop-ProcessTree $FrontendProcess "Vite"
    Stop-ProcessTree $BackendProcess "FastAPI"
    Write-Host "开发服务已停止。" -ForegroundColor Green
}
