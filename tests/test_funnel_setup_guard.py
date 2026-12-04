"""Funnel 启动脚本的四类实测故障回归（1.0.37 / 1.0.38）。

1. 1.0.37：tailnet 未启用 Funnel 时 ``tailscale.exe`` 打印提示后不退出，
   旧脚本同步等待导致窗口永远卡在「正在启用」——必须限时并提取启用链接。
2. 1.0.38：``Start-Process`` 在大小写双份代理变量下抛「字典中已添加关键字
   HTTPS_PROXY」而根本没启动——必须无条件清掉小写副本。
3. 1.0.38：``funnel --bg`` 成功时不设置退出码（``$p.ExitCode`` 为 ``$null``），
   PowerShell 里 ``$null -ne 0`` 为 True，导致成功被误判成失败——成功判据
   必须改为检查 ``funnel status`` 里的 Proxy 配置。
4. 错误输出必须落盘再读回，不能被 Out-String 吞掉。
"""

from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _script() -> str:
    # utf-8-sig 吃掉 BOM，脚本按规定带 UTF-8 BOM。
    return (ROOT / "funnel.ps1").read_text(encoding="utf-8-sig")


def test_funnel_command_is_time_limited():
    script = _script()
    assert "WaitForExit(25000)" in script
    assert "timedOut" in script
    assert "Stop-Process -Id $funnelProc.Id" in script


def test_tailnet_not_enabled_is_surfaced_with_link():
    script = _script()
    assert "Funnel is not enabled" in script
    assert r"login\.tailscale\.com/f/funnel" in script
    assert "启用后重新双击" in script


def test_funnel_output_is_not_buffered_away():
    """错误输出必须落盘再读出来，不能只靠 Out-String 吞掉。"""

    script = _script()
    assert "RedirectStandardError $funnelErrLog" in script
    assert "Get-Content -LiteralPath $f -Raw" in script


def test_proxy_case_collision_is_cleared_unconditionally():
    """1.0.38：大小写双份代理变量会让 Start-Process 直接抛异常。"""

    script = _script()
    assert "[System.Environment]::SetEnvironmentVariable($name, $null, 'Process')" in script
    # 必须是无条件 foreach，不能藏在 Get-ChildItem 的 catch 里。
    assert "foreach ($name in @('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'))" in script
    assert "Get-ChildItem Env: -ErrorAction Stop" not in script


def test_success_is_not_judged_by_exit_code():
    """1.0.38：funnel --bg 的 ExitCode 是 $null，$null -ne 0 为真会误判失败。"""

    script = _script()
    assert "$enableCode" not in script
    assert "$check -notmatch 'Proxy'" in script
    assert "不设置退出码" in script
