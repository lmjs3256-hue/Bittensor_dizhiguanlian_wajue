"""启动/停止脚本的进程清理回归测试（1.0.40）。

实测故障：双击启动旧进程仍在后台跑，占着 8766，新进程要么起不来、
要么读到旧代码；双击停止只按 pid 文件关一个，残留进程继续跑。

两条硬规则：

1. ``start.ps1`` 每次启动都无条件关闭旧进程（含占端口的另一个副本），
   等端口真正释放后用**原端口**起新进程，不再自动换端口并存。
2. ``stop.ps1`` 关闭本目录启动的所有进程：命令行指向本目录 ``run.py``
   的全部 python 进程 + 本目录的 cloudflared 隧道进程，而不是只关 pid
   文件里记的那一个。
"""

from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _script(name: str) -> str:
    # 按规定带 UTF-8 BOM，utf-8-sig 吃掉它再比较文本。
    return (ROOT / name).read_text(encoding="utf-8-sig")


# -- 启动：无条件关旧起新 ---------------------------------------------------

def test_start_closes_old_processes_unconditionally():
    script = _script("start.ps1")
    assert "function Stop-OldService" in script
    assert "Stop-OldService -CandidatePort $Port" in script
    # 旧的「版本一致就报 already running 直接退出」必须消失。
    assert "$restartNeeded" not in script
    assert "Service is already running" not in script
    assert "$serviceHere" not in script


def test_start_kills_every_python_process_of_this_directory():
    """pid 文件只记最后一个进程，残留的多个进程必须按命令行全关。"""

    script = _script("start.ps1")
    assert "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\"" in script
    assert "[regex]::Escape($Root.TrimEnd('\\')) + '\\\\run\\.py'" in script
    assert "$targets -notcontains $_.ProcessId" in script
    assert "Stop-Process -Id $targetPid -Force" in script


def test_start_also_closes_foreign_copy_holding_the_port():
    """另一个副本占端口时关掉它，而不是换端口让两份巡检并存。"""

    script = _script("start.ps1")
    assert "Get-NetTCPConnection -LocalPort $CandidatePort -State Listen" in script
    assert "$owner.CommandLine -match 'run\\.py'" in script
    # 端口被非本项目程序占用时明确报错；不能再自动 +1..+10 换端口。
    assert "仍被 $ownerName 占用，无法启动" in script
    assert "$fallback" not in script
    assert "$portOwner" not in script


def test_start_waits_for_port_release_before_spawning():
    script = _script("start.ps1")
    assert "if (Test-PortFree $CandidatePort) { break }" in script
    # 启动前再确认一次端口可用，否则新进程会绑定失败。
    assert "if (-not (Test-PortFree $Port))" in script


def test_start_clears_proxy_case_collision_unconditionally():
    """和 funnel.ps1 同源：Start-Process 遇到大小写双份代理会直接失败。"""

    script = _script("start.ps1")
    assert "Get-ChildItem Env: -ErrorAction Stop" not in script
    assert "foreach ($name in @('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'))" in script


# -- 停止：关闭本目录所有进程 -----------------------------------------------

def test_stop_closes_all_processes_not_only_pid_file():
    script = _script("stop.ps1")
    assert "function Stop-ByCommandLine" in script
    assert "if (Stop-ByPidFile) { $stopped = $true }" in script
    assert "if (Stop-ByCommandLine) { $stopped = $true }" in script
    assert "if (Stop-ByPort) { $stopped = $true }" in script
    # 不能再关完第一个就提前退出。
    assert "if (Stop-ByPidFile) { exit 0 }" not in script
    assert "if (Stop-ByPort) { exit 0 }" not in script


def test_stop_matches_this_directory_run_py_and_cloudflared():
    script = _script("stop.ps1")
    assert "[regex]::Escape($Root.TrimEnd('\\')) + '\\\\run\\.py'" in script
    assert "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\"" in script
    assert "Name='cloudflared.exe'" in script
    assert "$_.ExecutablePath -ieq $cfExe" in script
    assert "$_.CommandLine -match [regex]::Escape($Root.TrimEnd('\\'))" in script


def test_stop_waits_for_port_and_clears_dead_tunnel_url():
    script = _script("stop.ps1")
    assert "if (-not (Get-NetTCPConnection -LocalPort $Port -State Listen" in script
    assert "Remove-Item -LiteralPath (Join-Path $LogDir 'cloudflared.url')" in script
    assert "停止-公网分享.cmd" in script  # Funnel 入口要单独提示
