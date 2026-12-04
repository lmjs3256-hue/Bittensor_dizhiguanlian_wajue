"""Funnel 启用失败时的卡死保护回归测试（1.0.37）。

实测：tailnet 未启用 Funnel 时，``tailscale.exe funnel --bg`` 打印
``Funnel is not enabled on your tailnet`` 后**不退出**。旧脚本用
``& $Ts ... 2>&1 | Out-String`` 同步等待，窗口永远停在「正在启用 Funnel…」，
用户看不到任何错误。脚本必须自己限时等待，并把官方启用链接印出来。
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
