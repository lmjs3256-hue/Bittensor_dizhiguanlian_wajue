param(
    [int]$Port = 8766,
    # 甲方案：让其他设备（家里 / 公司 / 手机）通过 Tailscale 或局域网访问。
    # 会绑定 0.0.0.0 并要求访问口令，口令由 run.py 打印到 logs\wallet-link.stderr.log。
    [switch]$Remote,
    # 公网隧道模式（cloudflared）：在远程模式之上额外采信代理头里的真实来源，
    # 否则隧道进来的请求会被当成主机本机而免口令。
    [switch]$Tunnel
)

if ($Tunnel) { $Remote = $true }

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$LogDir = Join-Path $Root 'logs'
$OutLog = Join-Path $LogDir 'wallet-link.stdout.log'
$ErrLog = Join-Path $LogDir 'wallet-link.stderr.log'
$PidFile = Join-Path $LogDir 'wallet-link.pid'
$PortFile = Join-Path $LogDir 'wallet-link.port'
$HealthUrl = "http://127.0.0.1:$Port/api/health"

function Test-PortFree {
    param([int]$Candidate)
    $listener = $null
    try {
        $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $Candidate)
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($null -ne $listener) { $listener.Stop() }
    }
}

function Stop-OldService {
    param([int]$CandidatePort)

    $targets = @()

    # 1) 本目录 pid 文件记下的进程（最准）。
    if (Test-Path -LiteralPath $PidFile) {
        $rawPid = (Get-Content -LiteralPath $PidFile -Raw -ErrorAction SilentlyContinue)
        $oldPid = 0
        if ($null -ne $rawPid -and [int]::TryParse($rawPid.Trim(), [ref]$oldPid)) {
            $old = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
            if ($old -and $old.ProcessName -like 'python*') { $targets += $oldPid }
        }
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    }

    # 2) 命令行里指向本目录 run.py 的所有 python 进程。重复双击、上次强杀
    #    失败等都会留下多个残留进程，只按 pid 文件停一个是不够的。
    $rootPattern = [regex]::Escape($Root.TrimEnd('\')) + '\\run\.py'
    Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match $rootPattern } |
        ForEach-Object {
            if ($targets -notcontains $_.ProcessId) { $targets += $_.ProcessId }
        }

    # 3) 占着目标端口的本项目服务进程（可能是同一台机器上的另一个副本）。
    #    项目硬约束：一把 key 只能有一份巡检，绝不能因为端口被占就换端口并存。
    $conn = Get-NetTCPConnection -LocalPort $CandidatePort -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($conn) {
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)" -ErrorAction SilentlyContinue
        if ($owner -and $owner.Name -like 'python*' -and $owner.CommandLine -match 'run\.py') {
            if ($targets -notcontains $owner.ProcessId) { $targets += $owner.ProcessId }
        }
    }

    if ($targets.Count -eq 0) { return }

    Write-Host "正在关闭旧服务进程（$($targets -join ', ')）…"
    foreach ($targetPid in $targets) {
        Stop-Process -Id $targetPid -Force -ErrorAction SilentlyContinue
    }

    # 进程退出到端口可绑之间有延迟，必须等到真正释放，否则新进程会起不来。
    $deadline = (Get-Date).AddSeconds(20)
    foreach ($targetPid in $targets) {
        while ((Get-Date) -lt $deadline) {
            if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) { break }
            Start-Sleep -Milliseconds 300
        }
    }
    $releaseDeadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $releaseDeadline) {
        if (Test-PortFree $CandidatePort) { break }
        Start-Sleep -Milliseconds 300
    }
}

function Show-RemotePanel {
    # run.py 把「访问口令 + 各设备该用的地址」写进了 stderr 日志（本脚本重定向了输出），
    # 这里回显到当前窗口——不然用户为了一个口令还得去翻日志文件。
    $lines = @()
    if (Test-Path -LiteralPath $ErrLog) {
        # run.py 在 PYTHONUTF8=1 下写的是 UTF-8；PowerShell 5.1 的 Get-Content 默认按
        # 系统 ANSI（简中 GBK）读，不指定编码会把中文读成乱码。
        $lines = @(Get-Content -LiteralPath $ErrLog -Encoding UTF8 -ErrorAction SilentlyContinue |
            Select-String -Pattern '访问口令|Tailscale|局域网|其他网卡|未检测到|提醒|存在 data|公网入口|本机免验证' |
            ForEach-Object { $_.Line })
    }
    Write-Host ""
    if ($Tunnel) {
        Write-Host "============== 公网隧道模式已开启 ==============" -ForegroundColor Cyan
    } else {
        Write-Host "============== 远程访问已开启 ==============" -ForegroundColor Cyan
    }
    if ($lines.Count -gt 0) {
        $lines | ForEach-Object { Write-Host $_ }
    } else {
        Write-Host "口令与访问地址见日志：$ErrLog" -ForegroundColor Yellow
    }
    Write-Host "===========================================" -ForegroundColor Cyan
    Write-Host "记下上面的访问口令。窗口关闭后仍可在这个文件里找到：" -ForegroundColor Yellow
    Write-Host "  $ErrLog" -ForegroundColor Yellow
    Write-Host ""
}

New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
if (-not (Test-Path -LiteralPath $Python)) {
    $sharedPython = $env:BITTENSOR_PYTHON
    if ($sharedPython -and (Test-Path -LiteralPath $sharedPython)) {
        $Python = $sharedPython
    } else {
        $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $pythonCommand) {
            throw "未找到运行环境。请先双击本文件夹里的 安装.cmd，装完再启动。"
        }
        $Python = $pythonCommand.Source
    }
}

# 探测旧进程只为打印提示；是否重启不再由版本/模式决定——双击启动永远以磁盘上的
# 最新代码和本次指定的模式重新起一份（1.0.40）。
$oldVersion = ''
try {
    $health = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 2
    if ($health.service -eq 'bittensor-wallet-link-intel' -and $null -ne $health.version) {
        $oldVersion = ([string]$health.version).Trim()
    }
} catch {
    # 没有旧服务在跑，属正常情况。
}
$diskVersion = ''
$versionFile = Join-Path $Root 'VERSION'
if (Test-Path -LiteralPath $versionFile) {
    $diskVersion = (Get-Content -LiteralPath $versionFile -Raw -ErrorAction SilentlyContinue).Trim()
}

# 无条件关旧：版本相同、模式相同也要重启。只改了代码没升版本时老进程不会加载新代码；
# 留着旧进程还会占端口，让新进程绑定失败或读到旧数据。
Stop-OldService -CandidatePort $Port

if (-not (Test-PortFree $Port)) {
    $ownerName = '未知程序'
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) {
        $owner = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue
        if ($owner) { $ownerName = "$($owner.ProcessName) (PID $($owner.Id))" }
    }
    throw "端口 $Port 仍被 $ownerName 占用，无法启动。请关闭该程序，或用 .\start.ps1 -Port 8777 换端口。"
}

if ($oldVersion -and $diskVersion -and $oldVersion -ne $diskVersion) {
    Write-Host "旧进程版本 $oldVersion → 新版本 $diskVersion，已重新加载。"
} elseif ($oldVersion) {
    Write-Host "已关闭旧进程（$oldVersion），正在以最新代码启动。"
}

# 代理变量大小写双份会让 Start-Process 抛「字典中已添加关键字」而根本没启动，
# 和 funnel.ps1 保持一致：无条件清掉小写副本（1.0.40）。
foreach ($name in @('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy')) {
    [System.Environment]::SetEnvironmentVariable($name, $null, 'Process')
}

$env:PYTHONUTF8 = '1'
# --remote / --tunnel 会自己把 host 改成 0.0.0.0（并打印访问口令面板），
# 这里不再重复传 --host。
$runArgs = if ($Tunnel) {
    @((Join-Path $Root 'run.py'), '--tunnel', '--port', $Port)
} elseif ($Remote) {
    @((Join-Path $Root 'run.py'), '--remote', '--port', $Port)
} else {
    @((Join-Path $Root 'run.py'), '--host', '127.0.0.1', '--port', $Port)
}
$process = Start-Process -FilePath $Python `
    -ArgumentList $runArgs `
    -WorkingDirectory $Root `
    -WindowStyle Hidden `
    -RedirectStandardOutput $OutLog `
    -RedirectStandardError $ErrLog `
    -PassThru
Set-Content -LiteralPath $PidFile -Value $process.Id -Encoding ascii
# 端口一启动就记下来：即使等待超时，启动器也知道页面在哪个端口，不会打开错的地址。
Set-Content -LiteralPath $PortFile -Value $Port -Encoding ascii

# 首次启动时 Windows Defender 会扫描 python.exe 和一堆依赖，30 秒经常不够，
# 所以这里放宽到 90 秒，并每 10 秒提示一次，别让人以为卡死了。
$timeout = 90
$deadline = (Get-Date).AddSeconds($timeout)
$nextNotice = 10
while ((Get-Date) -lt $deadline) {
    try {
        $health = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 2
        if ($health.service -eq 'bittensor-wallet-link-intel') {
            $readyRoot = ''
            if ($null -ne $health.root) { $readyRoot = ([string]$health.root).TrimEnd('\') }
            if ($readyRoot -eq '' -or $readyRoot -ieq $Root.TrimEnd('\')) {
                Write-Host "Ready: http://127.0.0.1:$Port"
                if ($Remote) { Show-RemotePanel }
                exit 0
            }
        }
    } catch {
        Start-Sleep -Milliseconds 500
    }

    $elapsed = [int]($timeout - ($deadline - (Get-Date)).TotalSeconds)
    if ($elapsed -ge $nextNotice) {
        Write-Host "还在启动…已等 $elapsed 秒（首次启动要初始化，最长等 $timeout 秒）"
        $nextNotice += 10
    }
}
throw "服务没有在 $timeout 秒内就绪。请检查是否已有其他程序占用端口 $Port，或查看日志：$ErrLog"
