"""浮窗桌面位置与窗口大小记忆测试（1.0.51）。

覆盖：
- 主页面保存/读取 `subnetPulse.floatingWindowBounds`，与 floating.js 共用同一个键；
- 独立窗口打开时把上次的 left/top/width/height 传给 window.open；
- 画中画浮窗按上次保存的宽高调用 requestWindow，并持续跟踪窗口尺寸变化；
- 独立窗口页面在缩放、移动轮询与关闭前写回最新位置和大小。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_JS = (ROOT / "app" / "static" / "event-monitor" / "app.js").read_text(encoding="utf-8")
FLOATING_JS = (ROOT / "app" / "static" / "event-monitor" / "floating.js").read_text(encoding="utf-8")
INDEX_HTML = (ROOT / "app" / "static" / "event-monitor" / "index.html").read_text(encoding="utf-8")


def test_floating_bounds_shared_key_and_helpers():
    assert 'floatingWindowBounds: "subnetPulse.floatingWindowBounds"' in APP_JS
    assert "function readFloatingWindowBounds()" in APP_JS
    assert "function saveFloatingWindowBounds(bounds)" in APP_JS
    assert "function resolveFloatingWindowBounds()" in APP_JS
    assert "function trackFloatingWindowGeometry(target)" in APP_JS
    # 已有页内浮窗的位置记忆保留
    assert "inlineBounds: \"subnetPulse.inlineFloatingBounds\"" in APP_JS
    assert "restoreInlineFloatingBounds" in APP_JS
    assert "saveInlineFloatingBounds" in APP_JS


def test_independent_window_uses_saved_position_and_size():
    start = APP_JS.index("function openIndependentFloatingWindow(")
    end = APP_JS.index("async function openFloatingMonitor(", start)
    function_body = APP_JS[start:end]
    assert "popup=yes" in function_body
    assert "width=${size.width}" in function_body
    assert "height=${size.height}" in function_body
    assert "left=${size.x}" in function_body
    assert "top=${size.y}" in function_body
    assert "会记住上次在桌面的位置和大小" in function_body

    monitor_start = APP_JS.index("async function openFloatingMonitor(")
    monitor_body = APP_JS[monitor_start:monitor_start + 2600]
    assert "readFloatingWindowBounds()" in monitor_body
    assert "requestWindow({" in monitor_body
    assert "width: bounds.width" in monitor_body
    assert "height: bounds.height" in monitor_body
    assert "trackFloatingWindowGeometry(floating)" in monitor_body


def test_floating_page_persists_position_while_moving_and_on_close():
    assert 'const FLOATING_WINDOW_BOUNDS_KEY = "subnetPulse.floatingWindowBounds"' in FLOATING_JS
    assert "function persistFloatingWindowBounds()" in FLOATING_JS
    assert "window.screenX" in FLOATING_JS
    assert "window.outerWidth" in FLOATING_JS
    assert 'window.addEventListener("resize", persistFloatingWindowBounds)' in FLOATING_JS
    assert 'window.addEventListener("pagehide", persistFloatingWindowBounds)' in FLOATING_JS
    assert "setInterval(persistFloatingWindowBounds, 500)" in FLOATING_JS
    assert "initFloatingWindowBoundsTracking()" in FLOATING_JS


def test_dialog_copy_mentions_remembered_geometry():
    assert "记住上次的窗口大小" in INDEX_HTML
    assert "记住上次在桌面的位置与窗口大小" in INDEX_HTML
