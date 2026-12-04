param(
    [int]$Port = 0
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogDir = Join-Path $Root 'logs'
$PidFile = Join-Path $LogDir 'wallet-link.pid'
$PortFile = Join-Path $LogDir 'wallet-link.port'

# 同一台电脑可能有多份副本、各用不同端口：不指定端口时先看本目录最后一次实际使用的端口，
# 避免 pid 文件丢失时按 8766 把“原副本”停掉。
if ($Port -le 0 -and (Test-Path -LiteralPath $PortFile)) {
    $rawPort = (Get-Content -LiteralPath $PortFile -Raw -ErrorAction SilentlyContinue)
    $parsedPort = 0
    if ($null -ne $rawPort -and [int]::TryParse($rawPort.Trim(), [ref]$parsedPort) -and $parsedPort -gt 0) {
        $Port = $parsedPort
    }
}
if ($Port -le 0) { $Port = 8766 }

function Stop-ByPidFile {
    if (-not (Test-Path -LiteralPath $PidFile)) { return $false }
    $raw = (Get-Content -LiteralPath $PidFile -Raw).Trim()
    $processId = 0
    if (-not [int]::TryParse($raw, [ref]$processId)) {
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        return $false
    }
    $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
    if ($process -and $process.ProcessName -like 'python*') {
        Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
        Write-Host "已停止服务（进程 $processId）。"
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        return $true
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    return $false
}

function Stop-ByCommandLine {
    # PID 文件只记最后一个进程；重复双击、上次强杀失败会留下多个残留，
    # 所以按命令行把「本目录 run.py」的所有 python 进程一次关干净（1.0.40）。
    $targets = @()
    $rootPattern = [regex]::Escape($Root.TrimEnd('\')) + '\\run\.py'
    Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match $rootPattern } |
        ForEach-Object {
            if ($targets -notcontains $_.ProcessId) { $targets += $_.ProcessId }
        }
    foreach ($targetPid in $targets) {
        Stop-Process -Id $targetPid -Force -ErrorAction SilentlyContinue
        Write-Host "已停止服务（进程 $targetPid）。"
    }

    # 本目录启动的 cloudflared 隧道进程：命令行可能不带路径，所以同时看 ExecutablePath。
    $cfExe = Join-Path $Root 'tools\cloudflared.exe'
    $cfTargets = @()
    Get-CimInstance Win32_Process -Filter "Name='cloudflared.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            ($_.ExecutablePath -and $_.ExecutablePath -ieq $cfExe) -or
            ($_.CommandLine -match [regex]::Escape($Root.TrimEnd('\')))
        } |
        ForEach-Object {
            if ($cfTargets -notcontains $_.ProcessId) { $cfTargets += $_.ProcessId }
        }
    foreach ($targetPid in $cfTargets) {
        Stop-Process -Id $targetPid -Force -ErrorAction SilentlyContinue
        Write-Host "已停止本目录的公网隧道进程（$targetPid）。"
    }
    if ($cfTargets.Count -gt 0) {
        Remove-Item -LiteralPath (Join-Path $LogDir 'cloudflared.url') -Force -ErrorAction SilentlyContinue
    }
    return ($targets.Count + $cfTargets.Count) -gt 0
}

function Stop-ByPort {
    # PID 文件丢失时按端口兜底：只关占用本端口的本项目服务进程，不碰其他程序。
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $conn) { return $false }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)" -ErrorAction SilentlyContinue
    if (-not $process) { return $false }
    if ($process.Name -like 'python*' -and $process.CommandLine -match 'run\.py') {
        Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "已停止端口 $Port 上的服务（进程 $($process.ProcessId)）。"
        return $true
    }
    Write-Host "端口 $Port 被其他程序占用（$($process.Name)，PID $($process.ProcessId)），未做处理。"
    return $false
}

$stopped = $false
if (Stop-ByPidFile) { $stopped = $true }
if (Stop-ByCommandLine) { $stopped = $true }
if (Stop-ByPort) { $stopped = $true }

if ($stopped) {
    # 等端口真正释放再返回，避免紧接着双击启动又撞上端口未关干净。
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline) {
        if (-not (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) { break }
        Start-Sleep -Milliseconds 300
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    Write-Host "本目录的服务进程已全部关闭。"
    if (Test-Path -LiteralPath (Join-Path $LogDir 'funnel.url')) {
        Write-Host "提示：Tailscale Funnel 入口还开着（公网链接会打不开）。要关入口请双击 停止-公网分享.cmd。" -ForegroundColor Yellow
    }
} else {
    Write-Host '本目录的服务当前没有在运行。'
}
