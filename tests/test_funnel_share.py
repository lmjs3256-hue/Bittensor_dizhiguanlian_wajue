"""Tailscale Funnel 公网分享回归测试（1.0.36）。

必须同时守住两件事：

1. Funnel 的 ``*.ts.net`` 固定网址能被启动面板读到；Funnel 关掉后旧网址
   不再显示（Funnel 跑在 tailscaled 里，不能套用 cloudflared 的进程判断）。
2. Funnel 从回环转进来的请求带 ``X-Forwarded-For``，必须过口令，不能被
   当成「坐在主机前的本机浏览器」。
"""

from __future__ import annotations

from pathlib import Path

import pytest


FUNNEL_URL = "https://pc-20260506jbna.tailea9077.ts.net"
CLOUDFLARE_URL = "https://abc-def-ghi.trycloudflare.com"
ROOT = Path(__file__).resolve().parents[1]


def test_funnel_url_is_read_from_file(tmp_path, monkeypatch):
    import run
    from app import netinfo

    url_file = tmp_path / "funnel.url"
    url_file.write_text(FUNNEL_URL + "\n", encoding="utf-8")
    monkeypatch.setattr(run, "_tunnel_url_file", lambda: url_file)
    monkeypatch.setattr(netinfo, "funnel_running", lambda: True)

    assert run._read_tunnel_url(0) == FUNNEL_URL


def test_funnel_url_ignored_when_funnel_off(tmp_path, monkeypatch):
    """Funnel 关掉后文件还在，不能拿死网址误导用户。"""

    import run
    from app import netinfo

    url_file = tmp_path / "funnel.url"
    url_file.write_text(FUNNEL_URL, encoding="utf-8")
    monkeypatch.setattr(run, "_tunnel_url_file", lambda: url_file)
    monkeypatch.setattr(netinfo, "funnel_running", lambda: False)

    assert run._read_tunnel_url(0) == ""


def test_funnel_url_rejects_garbage(tmp_path, monkeypatch):
    import run
    from app import netinfo

    url_file = tmp_path / "funnel.url"
    url_file.write_text("not-a-url", encoding="utf-8")
    monkeypatch.setattr(run, "_tunnel_url_file", lambda: url_file)
    monkeypatch.setattr(netinfo, "funnel_running", lambda: True)

    assert run._read_tunnel_url(0) == ""


def test_funnel_url_file_takes_priority(tmp_path, monkeypatch):
    """异常退出留下两个文件时，固定网址优先，绝不读回上一次的临时链接。"""

    import run

    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "funnel.url").write_text(FUNNEL_URL, encoding="utf-8")
    (logs / "cloudflared.url").write_text(CLOUDFLARE_URL, encoding="utf-8")
    monkeypatch.setattr(run, "__file__", str(tmp_path / "run.py"))

    assert run._tunnel_url_file().name == "funnel.url"


def test_cloudflared_url_still_works(tmp_path, monkeypatch):
    """新增 Funnel 不能把老隧道的临时网址读坏了。"""

    import run
    from app import netinfo

    url_file = tmp_path / "cloudflared.url"
    url_file.write_text(CLOUDFLARE_URL, encoding="utf-8")
    monkeypatch.setattr(run, "_tunnel_url_file", lambda: url_file)
    monkeypatch.setattr(netinfo, "cloudflared_running", lambda: True)

    assert run._read_tunnel_url(0) == CLOUDFLARE_URL


# -- 网页面板：1.0.39 修复 -------------------------------------------------

def test_active_tunnel_url_file_is_shared_by_panel_and_banner(tmp_path):
    """网址文件的选择只有一处实现，启动横幅和网页面板必须共用。"""

    from app import netinfo

    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "funnel.url").write_text(FUNNEL_URL, encoding="utf-8")
    (logs / "cloudflared.url").write_text(CLOUDFLARE_URL, encoding="utf-8")

    assert netinfo.active_tunnel_url_file(logs).name == "funnel.url"
    (logs / "funnel.url").unlink()
    assert netinfo.active_tunnel_url_file(logs).name == "cloudflared.url"


def test_panel_shows_funnel_address_and_fixed_url_hint(funnel_settings, tmp_path, monkeypatch):
    """Funnel 已启用时，网页「远程访问」面板必须出现公网地址和固定网址说明。

    1.0.36 只改了 run.py，页面接口仍写死 cloudflared.url：脚本把地址写进
    funnel.url 后页面一条公网入口都不显示，用户以为没启动成功。
    """

    import app.main as main_module
    from app import access as access_mod
    from app import netinfo

    monkeypatch.setenv("WALLET_LINK_REMOTE", "1")
    monkeypatch.setattr(access_mod, "remote_enabled", lambda: True)
    monkeypatch.setattr(netinfo, "funnel_running", lambda: True)
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "funnel.url").write_text(FUNNEL_URL, encoding="utf-8")
    (logs / "cloudflared.url").write_text(CLOUDFLARE_URL, encoding="utf-8")
    monkeypatch.setattr(main_module, "ROOT_DIR", tmp_path)

    payload = _client().get("/api/access/status").json()
    tunnel_items = [i for i in payload["endpoints"]["items"] if i["kind"] == "公网隧道"]
    assert len(tunnel_items) == 1
    assert tunnel_items[0]["value"] == FUNNEL_URL
    assert "固定不变" in tunnel_items[0]["hint"]


def test_panel_drops_funnel_url_when_funnel_is_off(funnel_settings, tmp_path, monkeypatch):
    """关掉 Funnel 后页面不能留着一条死链接。"""

    import app.main as main_module
    from app import access as access_mod
    from app import netinfo

    monkeypatch.setenv("WALLET_LINK_REMOTE", "1")
    monkeypatch.setattr(access_mod, "remote_enabled", lambda: True)
    monkeypatch.setattr(netinfo, "funnel_running", lambda: False)
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "funnel.url").write_text(FUNNEL_URL, encoding="utf-8")
    monkeypatch.setattr(main_module, "ROOT_DIR", tmp_path)

    payload = _client().get("/api/access/status").json()
    assert not [i for i in payload["endpoints"]["items"] if i["kind"] == "公网隧道"]


def test_panel_copy_does_not_claim_every_tunnel_url_changes():
    """前端不能再把 Funnel 的固定地址说成「每次重启都会换」。"""

    script = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "Funnel 地址固定" in script
    assert '"公网隧道已就绪；网址每次重启都会换。"' not in script


# -- 鉴权：Funnel 转发必须当成远程 -----------------------------------------

TUNNEL_PEER = ("127.0.0.1", 54123)
PUBLIC_IP = "198.51.100.7"


@pytest.fixture()
def funnel_settings(tmp_path, monkeypatch):
    from app import settings_store

    monkeypatch.setenv("WALLET_LINK_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.delenv("WALLET_LINK_REMOTE", raising=False)
    monkeypatch.delenv("WALLET_LINK_TRUST_PROXY", raising=False)
    from app import license as license_mod

    monkeypatch.setattr(license_mod, "is_licensed", lambda: True)
    return tmp_path / "settings.json"


def _client():
    from fastapi.testclient import TestClient

    import app.main as main_module

    return TestClient(main_module.app, client=TUNNEL_PEER)


def test_funnel_request_needs_token(funnel_settings, monkeypatch):
    """Funnel 转发的 X-Forwarded-For 让公网访客无法免口令进站。"""

    from app import access

    monkeypatch.setenv("WALLET_LINK_REMOTE", "1")
    token, _ = access.ensure_token()
    assert token

    response = _client().get(
        "/api/library", headers={"X-Forwarded-For": PUBLIC_IP}
    )
    assert response.status_code == 401
    assert response.json()["code"] == "need_access_token"


def test_funnel_request_accepts_token(funnel_settings, monkeypatch):
    from app import access

    monkeypatch.setenv("WALLET_LINK_REMOTE", "1")
    token, _ = access.ensure_token()

    response = _client().get(
        "/api/library",
        headers={"X-Forwarded-For": PUBLIC_IP, "X-Access-Token": token},
    )
    assert response.status_code == 200
