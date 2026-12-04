param(
    [int]$Port = 8766
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogDir = Join-Path $Root 'logs'
$ErrLog = Join-Path $LogDir 'wallet-link.stderr.log'
$UrlFile = Join-Path $LogDir 'funnel.url'
$CloudflaredUrl = Join-Path $LogDir 'cloudflared.url'
$LaunchStateFile = Join-Path $LogDir 'remote-launch.json'
$HealthUrl = "http://127.0.0.1:$Port/api/health"

# 网页面板底部的「上次启动」读 logs/remote-launch.json。旧文件里停着 11 月的
# cloudflared 死链接，Funnel 又不写它，于是地址栏有了、下面还是旧提示（1.0.39）。
# 用 .NET 写无 BOM UTF-8：PowerShell 5.1 的 Set-Content -Encoding UTF8 带 BOM，
# Python 的 json.loads 读不了。
function Write-FunnelLaunchState {
    param([string]$State, [string]$Message, [string]$Url)
    $utc = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    $data = [ordered]@{
        state = $State
        mode = 'funnel'
        message = $Message
        url = $Url
        updated_at = $utc
    }
    if ($State -eq 'ready') {
        $data['started_at'] = $utc
        $data['finished_at'] = $utc
    }
    $json = $data | ConvertTo-Json -Compress
    [System.IO.File]::WriteAllText($LaunchStateFile, $json, [System.Text.UTF8Encoding]::new($false))
}

# PowerShell 5.1 在存在仅大小写不同的代理变量（HTTP_PROXY / http_proxy）时，
# Start-Process 会抛「字典中已添加关键字 HTTPS_PROXY / https_proxy」而直接失败。
# 实测：Get-ChildItem Env: 有时不抛、但 Start-Process 抛——所以必须无条件清掉
# 小写副本，不能像以前那样等 Get-ChildItem 报错才清（1.0.38 修复）。
foreach ($name in @('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy')) {
    [System.Environment]::SetEnvironmentVariable($name, $null, 'Process')
}

New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

if (-not (Test-Path -LiteralPath (Join-Path $Root '.venv\Scripts\python.exe'))) {
    Write-Host ""
    Write-Host "[!] 你还没有安装运行环境。请先双击 安装.cmd，完成后再运行本脚本。" -ForegroundColor Yellow
    Write-Host ""
    Read-Host "按回车键关闭"
    exit 1
}

# -- 1. 定位 Tailscale CLI -------------------------------------------------
$tsCmd = Get-Command tailscale.exe -ErrorAction SilentlyContinue
if ($tsCmd) {
    $Ts = $tsCmd.Source
} elseif (Test-Path -LiteralPath 'C:\Program Files\Tailscale\tailscale.exe') {
    $Ts = 'C:\Program Files\Tailscale\tailscale.exe'
} else {
    Write-Host ""
    Write-Host "[!] 没找到 Tailscale。请先安装并登录，再运行本脚本。" -ForegroundColor Red
    Write-Host "    下载：https://tailscale.com/download/windows" -ForegroundColor Yellow
    Write-Host ""
    Read-Host "按回车键关闭"
    exit 1
}
Write-Host "Tailscale：$Ts"

# -- 2. 检查登录状态 -------------------------------------------------------
$raw = (& $Ts status --json 2>&1 | Out-String)
if ($raw -match '401 Unauthorized|already in use by') {
    Write-Host ""
    Write-Host "[!] Tailscale 的本地管理接口被另一个 Windows 账户占用。" -ForegroundColor Red
    Write-Host "    当前账户：$env:USERNAME。占用者见上面的 401 原文。" -ForegroundColor Yellow
    Write-Host "    解决：切到占用账户退出 Tailscale 托盘程序（Exit，不是 Disconnect），" -ForegroundColor Yellow
    Write-Host "    再回到本账户登录；或在占用账户下以管理员身份执行：" -ForegroundColor Yellow
    Write-Host "      tailscale set --operator=$env:USERNAME" -ForegroundColor Yellow
    Write-Host ""
    Read-Host "按回车键关闭"
    exit 1
}
try {
    $state = $raw | ConvertFrom-Json
} catch {
    Write-Host ""
    Write-Host "[!] 读不到 Tailscale 状态：$($_.Exception.Message)" -ForegroundColor Red
    Read-Host "按回车键关闭"
    exit 1
}
if (-not $state.Self -or -not $state.Self.DNSName -or $state.Self.Online -ne $true) {
    Write-Host ""
    Write-Host "[!] Tailscale 还没登录。请先登录并确认拿到 100.x 地址。" -ForegroundColor Red
    Write-Host "    登录后可再运行 `tailscale status` 验证。" -ForegroundColor Yellow
    Write-Host ""
    Read-Host "按回车键关闭"
    exit 1
}
# status --json 的 DNSName 带结尾的点，URL 里不能留。
$publicUrl = "https://" + ($state.Self.DNSName -replace '\.$', '')
Write-Host "tailnet 地址：$publicUrl"

# -- 3. 配置 Funnel --------------------------------------------------------
# Funnel 是 tailscaled 的持久配置（不是独立进程），端口转发由系统服务执行。
# 只有 tailnet 成员或拿到这条公开 URL 的人能连；转发带 X-Forwarded-For，
# 所以本项目的口令校验会把公网访客当成远程，而不是「主机本机」。
$funnelJson = (& $Ts funnel status --json 2>&1 | Out-String)
if ($funnelJson.Trim() -notin @('', '{}') -and $funnelJson -notmatch [regex]::Escape("localhost:$Port")) {
    Write-Host "检测到已有 Funnel 指向别的地址，先重置…" -ForegroundColor Yellow
    $null = & $Ts funnel reset 2>&1
}
Write-Host "正在启用 Funnel（公网 443 → 本机 $Port）…"
# tailscale.exe 在 tailnet 未启用 Funnel 时会打印提示但**不退出**（实测卡死），
# 所以必须自己限时等待，并把输出重新导出来给用户看，不能让窗口永远停在
# 「正在启用」。Start-Process 的重定向让错误不再被 Out-String 缓冲吞掉。
$funnelOutLog = Join-Path $LogDir 'funnel-setup.out.log'
$funnelErrLog = Join-Path $LogDir 'funnel-setup.err.log'
Remove-Item -LiteralPath $funnelOutLog, $funnelErrLog -Force -ErrorAction SilentlyContinue
$funnelProc = Start-Process -FilePath $Ts `
    -ArgumentList @('funnel', '--bg', '--https=443', "localhost:$Port") `
    -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $funnelOutLog -RedirectStandardError $funnelErrLog
$timedOut = -not $funnelProc.WaitForExit(25000)
if ($timedOut) {
    Stop-Process -Id $funnelProc.Id -Force -ErrorAction SilentlyContinue
}
# 不要用 ExitCode 判断成功：tailscale funnel --bg 后台模式不设置退出码
# （实测 $p.ExitCode 为 $null），而 PowerShell 里 $null -ne 0 为 True，
# 会导致每次成功后都被误判成失败（1.0.38 修复）。真正的判据是下面的
# funnel status 里有没有 Proxy 配置。
$funnelOut = ''
foreach ($f in @($funnelOutLog, $funnelErrLog)) {
    if (Test-Path -LiteralPath $f) {
        $funnelOut += (Get-Content -LiteralPath $f -Raw -Encoding UTF8)
    }
}
$check = (& $Ts funnel status --json 2>&1 | Out-String)

# 把官方给的启用链接直接印出来，用户不用自己翻网页找入口。
if ($funnelOut -match 'Funnel is not enabled') {
    $linkMatch = [regex]::Match($funnelOut, 'https://login\.tailscale\.com/f/funnel\S*')
    $enableLink = if ($linkMatch.Success) { $linkMatch.Value } else { 'https://login.tailscale.com/admin/machines' }
    Write-Host ""
    Write-Host "[!] 你的 tailnet 还没启用 Funnel 功能（脚本已等 25 秒后退出）。" -ForegroundColor Red
    Write-Host "    打开这个链接，登录后在页面上启用 Funnel：" -ForegroundColor Yellow
    Write-Host "    $enableLink" -ForegroundColor Cyan
    Write-Host "    启用后重新双击 启动-公网分享.cmd 即可。" -ForegroundColor Yellow
    Write-Host ""
    Read-Host "按回车键关闭"
    exit 1
}
if ($timedOut -or $check -notmatch 'Proxy' -or $check.Trim() -in @('', '{}')) {
    Write-Host ""
    Write-Host "[!] Funnel 启用失败。" -ForegroundColor Red
    if ($funnelOut.Trim()) { Write-Host $funnelOut -ForegroundColor Yellow }
    Write-Host "    常见原因：Tailscale 未登录、本地 API 被其他账户占用、443 端口被其他程序占用。" -ForegroundColor Yellow
    Write-Host "    诊断命令：`"$Ts`" funnel status" -ForegroundColor Yellow
    Write-Host ""
    Read-Host "按回车键关闭"
    exit 1
}

# 两种隧道不能同时进面板：它们各自写一个网址文件，互相清掉对方的旧文件，
# 免得启动面板读到上一次的死地址。
Set-Content -LiteralPath $UrlFile -Value $publicUrl -Encoding ascii
Remove-Item -LiteralPath $CloudflaredUrl -Force -ErrorAction SilentlyContinue
Write-FunnelLaunchState -State 'ready' -Message "公网分享已就绪：$publicUrl" -Url $publicUrl

# -- 4. 启动服务（隧道模式） -----------------------------------------------
# 网址已落盘，run.py 启动时就能把公网入口写进控制台和启动日志。
# 必须开子进程调用：start.ps1 里有多处 exit，直接 & 调用会把本窗口一起结束。
Write-Host "正在启动服务（公网分享模式）…"
$startScript = Join-Path $Root 'start.ps1'
$launcher = Start-Process -FilePath 'powershell.exe' `
    -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $startScript, '-Port', $Port, '-Tunnel') `
    -WorkingDirectory $Root -NoNewWindow -Wait -PassThru
if ($launcher.ExitCode -ne 0) {
    Write-Host "[!] 服务启动失败（退出码 $($launcher.ExitCode)），详见 $ErrLog" -ForegroundColor Red
    Read-Host "按回车键关闭"
    exit 1
}

try {
    $health = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 5
    if ($health.service -ne 'bittensor-wallet-link-intel') { throw '服务标识不匹配' }
} catch {
    Write-Host "[!] 服务没有就绪，详见 $ErrLog" -ForegroundColor Red
    Read-Host "按回车键关闭"
    exit 1
}

$token = ''
if (Test-Path -LiteralPath $ErrLog) {
    $hint = @(Get-Content -LiteralPath $ErrLog -Encoding UTF8 -ErrorAction SilentlyContinue |
        Select-String -Pattern '访问口令' | ForEach-Object { $_.Line })
    $matchToken = [regex]::Match(($hint -join "`n"), '访问口令\s+([A-Z0-9-]{8,})')
    if ($matchToken.Success) { $token = $matchToken.Groups[1].Value }
}

Write-Host ""
Write-Host "============ 公网分享已就绪 ============" -ForegroundColor Green
Write-Host " 把这个网址发给朋友（对方不用装 Tailscale）:" -ForegroundColor Cyan
Write-Host "   $publicUrl" -ForegroundColor White
Write-Host ""
if ($token) {
    Write-Host " 访问口令：$token" -ForegroundColor Cyan
    Write-Host "   网址 + 口令一起发；朋友首次打开输入，之后浏览器记住 90 天。"
}
Write-Host ""
Write-Host " 本机访问：http://127.0.0.1:$Port" -ForegroundColor DarkGray
Write-Host "--------------------------------------"
Write-Host " 注意 1  这个网址固定不变，重启后仍可用（前提是服务已启动、Tailscale 在线）。"
Write-Host " 注意 2  Funnel 是公网入口。不分享了就双击 停止-公网分享.cmd 关掉它。"
Write-Host " 注意 3  别在别的电脑上再启动一份服务：同一把 API key 会互相抢额度（429）。"
Write-Host "======================================"
Write-Host ""

# -- 5. 守护：Funnel 被外部关掉时提示 --------------------------------------
# tailscaled 不会因为本窗口关闭而停止转发，所以这里只做状态提示，不做清理：
# 关掉窗口不该把朋友正在用的分享掐断。要关请走 停止-公网分享.cmd。
try {
    while ($true) {
        Start-Sleep -Seconds 10
        $now = (& $Ts funnel status --json 2>&1 | Out-String)
        if ($now.Trim() -in @('', '{}')) {
            Write-Host "[!] Funnel 已被关闭，公网网址失效。" -ForegroundColor Yellow
            Write-Host "    本机 http://127.0.0.1:$Port 仍可访问；重新双击 启动-公网分享.cmd 恢复。" -ForegroundColor Yellow
            break
        }
    }
} finally {
    Remove-Item -LiteralPath $UrlFile -Force -ErrorAction SilentlyContinue
    Write-FunnelLaunchState -State 'idle' -Message '' -Url ''
}
