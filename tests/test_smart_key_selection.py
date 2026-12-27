# -*- coding: utf-8 -*-
"""1.0.48 API key 智能选用：额度耗尽自动停用并当场换 key 重试。

起因：用户配了两把 key，其中一把本月额度用完，但地址关联每次都打在第一把上
导致查询失败。根因不是「没有 key 池」，而是 401/403/402 只冷却 10 分钟、
crawl.py 收到 TaostatsAuthError 就判 fatal 终止作业，且冷却只存内存、重启清零。

用户确认口径：① 额度耗尽/鉴权失效自动长期停用并落盘；② 页面支持手动停用/启用；
③ 全链路统一自动换 key 重试。
"""

from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
import app.taostats as taostats
from app import settings_store
from app.crawl import CrawlState, TaostatsCrawl
from app.relation_config import LinkPolicy
from http_stub import as_http_get

ADDRESS = "5Gy8difKxYXC32zqk7kufGHpxsSBuGozbZ7Zo1iySsQCjEbt"
EMPTY_TRANSFERS = {
    "data": [],
    "pagination": {
        "next_page": None,
        "per_page": 200,
        "total_pages": 1,
        "total_items": 0,
    },
}
EMPTY_STAKE = {"data": [], "pagination": {"total_items": 0}}
EMPTY_VALIDATORS = {"data": []}
EMPTY_ACCOUNT = {"data": [{"balance_tao": "1.5", "balance_total": "1.5"}]}


def _response(status: int, payload=None, text: str | None = None) -> httpx.Response:
    req = httpx.Request("GET", "https://api.taostats.io/v1/transfers")
    if text is not None:
        return httpx.Response(status, text=text, request=req)
    return httpx.Response(status, json=payload or {}, request=req)


def _used_key(headers: dict | None) -> str:
    return str((headers or {}).get("Authorization") or "")


@pytest.fixture(autouse=True)
def clean_key_state(monkeypatch):
    taostats.reset_client_state_for_tests()
    taostats.reset_key_pool_for_tests()
    monkeypatch.delenv("TAOSTATS_API_KEY", raising=False)
    yield
    taostats.reset_key_pool_for_tests()
    taostats.reset_client_state_for_tests()


def _install_pool(*secrets: str) -> None:
    taostats.set_key_pool(
        [{"key": secret, "label": f"K{index}"} for index, secret in enumerate(secrets)]
    )


class TestSmartFallback:
    def test_401_switches_to_second_key_within_same_request(self, monkeypatch):
        """第一把 401 时，同一请求当场换第二把完成，不再把作业判 fatal。"""

        _install_pool("key-A-fail", "key-B-ok")
        used: list[str] = []

        def fake_get(url, *, headers=None, **kwargs):
            key = _used_key(headers)
            used.append(key)
            if key == "key-A-fail":
                return _response(401, text="Unauthorized")
            return _response(200, EMPTY_TRANSFERS)

        monkeypatch.setattr(taostats, "_http_get", as_http_get(fake_get))
        page = taostats.get_transfer_page_query(address=ADDRESS)

        assert page.rows == []
        assert used == ["key-A-fail", "key-B-ok"]
        states = taostats.key_pool_status()
        assert states[0]["disabled"] is True
        assert states[1]["disabled"] is False

    def test_403_auto_disables_and_persists_across_restart(self, monkeypatch, tmp_path):
        """额度耗尽自动停用并落盘；重启后仍跳过，不会又打在第一把上。"""

        monkeypatch.setenv("WALLET_LINK_SETTINGS", str(tmp_path / "settings.json"))
        settings_store.save_api_keys(
            [{"key": "key-A-used", "label": "主号"}, {"key": "key-B-fresh", "label": "备用"}]
        )
        taostats.set_key_disable_persister(settings_store.save_key_disabled)
        taostats.set_key_pool(settings_store.load_api_keys())
        used: list[str] = []

        def fake_get(url, *, headers=None, **kwargs):
            key = _used_key(headers)
            used.append(key)
            if key == "key-A-used":
                return _response(403, text="Forbidden: monthly quota exhausted")
            return _response(200, EMPTY_TRANSFERS)

        monkeypatch.setattr(taostats, "_http_get", as_http_get(fake_get))
        taostats.get_transfer_page_query(address=ADDRESS)

        stored = settings_store.load_api_keys()
        assert stored[0]["disabled"] is True
        assert stored[1]["disabled"] is False

        used.clear()
        taostats.reset_key_pool_for_tests()
        taostats.reset_client_state_for_tests()
        taostats.set_key_pool(settings_store.load_api_keys())
        taostats.get_transfer_page_query(address=ADDRESS)
        assert used == ["key-B-fresh"], "重启后第一把仍应被跳过"

    @pytest.mark.parametrize(
        "status,body",
        [
            (402, "Payment required"),
            (400, "You have exhausted your monthly credits"),
        ],
    )
    def test_402_and_quota_body_marker_disable_key(self, monkeypatch, status, body):
        """402 与含额度耗尽关键词的 4xx 都要识别为 key 不可用并换 key。"""

        _install_pool("key-A-quota", "key-B-ok")
        used: list[str] = []

        def fake_get(url, *, headers=None, **kwargs):
            key = _used_key(headers)
            used.append(key)
            if key == "key-A-quota":
                return _response(status, text=body)
            return _response(200, EMPTY_TRANSFERS)

        monkeypatch.setattr(taostats, "_http_get", as_http_get(fake_get))
        taostats.get_transfer_page_query(address=ADDRESS)
        assert used == ["key-A-quota", "key-B-ok"]
        assert taostats.key_pool_status()[0]["disabled"] is True

    def test_429_only_cools_down_not_disables(self, monkeypatch):
        """429 是每分钟限流，只冷却 60 秒，不应该长期停用。"""

        _install_pool("key-A-429", "key-B-ok")
        used: list[str] = []

        def fake_get(url, *, headers=None, **kwargs):
            key = _used_key(headers)
            used.append(key)
            if key == "key-A-429":
                return _response(429, text="Too many requests")
            return _response(200, EMPTY_TRANSFERS)

        monkeypatch.setattr(taostats, "_http_get", as_http_get(fake_get))
        taostats.get_transfer_page_query(address=ADDRESS)
        assert used == ["key-A-429", "key-B-ok"]
        first = taostats.key_pool_status()[0]
        assert first["disabled"] is False
        assert first["cooldown_seconds"] > 0

    def test_all_keys_disabled_reports_clear_error(self, monkeypatch):
        """全部 key 停用时给出明确提示，不静默重试。"""

        _install_pool("key-A-dead", "key-B-dead")
        monkeypatch.setattr(
            taostats, "_http_get", as_http_get(lambda *_a, **_k: _response(401, text="Unauthorized"))
        )
        with pytest.raises(taostats.TaostatsAuthError, match="停用|额度耗尽"):
            taostats.get_transfer_page_query(address=ADDRESS)
        assert all(item["disabled"] for item in taostats.key_pool_status())

    @pytest.mark.parametrize(
        "call,url,payload",
        [
            (lambda: taostats.get_account_profile(ADDRESS), "/v1/account/", EMPTY_ACCOUNT),
            (lambda: taostats.get_stake_transfer_page(ADDRESS, 1), "/v1/subnets/stake-events", EMPTY_STAKE),
            (lambda: taostats.get_active_validator_addresses(), "/v1/validators/active", EMPTY_VALIDATORS),
            (lambda: taostats.get_exchange_addresses(), "/v1/extrinsics", EMPTY_VALIDATORS),
        ],
    )
    def test_all_taostats_endpoints_use_fallback(self, monkeypatch, call, url, payload):
        """账户画像、stake 事件、验证者和交易所名单都走同一套自动切换。"""

        _install_pool("key-A-dead", "key-B-live")
        used: list[str] = []

        def fake_get(request_url, *, headers=None, **kwargs):
            key = _used_key(headers)
            used.append(key)
            if key == "key-A-dead":
                return _response(403, text="quota exceeded")
            return _response(200, payload)

        monkeypatch.setattr(taostats, "_http_get", as_http_get(fake_get))
        call()
        assert used == ["key-A-dead", "key-B-live"]

    def test_outbound_circuit_does_not_consume_key_windows(self, monkeypatch):
        """出站熔断时直接快速失败，不把池内每把 key 的本地窗口白占一遍。"""

        _install_pool("key-A", "key-B")
        monkeypatch.setattr(
            taostats, "_http_get", as_http_get(lambda *_a, **_k: _response(200, EMPTY_TRANSFERS))
        )
        with taostats._proxy_state_lock:
            taostats._outbound_circuit_until = time.monotonic() + 60
        try:
            with pytest.raises(taostats.TaostatsUnavailableError, match="熔断"):
                taostats.get_transfer_page_query(address=ADDRESS)
            assert all(item["remaining"] == 5 for item in taostats.key_pool_status())
        finally:
            with taostats._proxy_state_lock:
                taostats._outbound_circuit_until = 0.0

    def test_single_key_compat_path_follows_active_key(self):
        """单 key 兼容路径不再固定返回第一把。"""

        _install_pool("key-A-used", "key-B-live")
        taostats._note_key_failure(
            taostats._key_pool[0].key_id, taostats.TaostatsAuthError("401")
        )
        assert taostats._configured_api_key() == "key-B-live"

    def test_crawl_continues_when_first_key_exhausted(self, monkeypatch):
        """crawl 层不会因为单把 key 失效就判 fatal_error。"""

        _install_pool("key-A-dead", "key-B-live")
        monkeypatch.setattr(
            taostats,
            "_http_get",
            as_http_get(
                lambda url, *, headers=None, **kw: _response(403, text="quota")
                if _used_key(headers) == "key-A-dead"
                else _response(200, EMPTY_TRANSFERS)
            ),
        )
        state = CrawlState(seed=ADDRESS, depth=2, policy=LinkPolicy())
        crawl = TaostatsCrawl(
            state,
            fetch_transfer=taostats.get_transfer_page,
            fetch_stake=lambda *_a, **_k: _response(200, EMPTY_STAKE),
            record_request=lambda *_a, **_k: None,
        )
        crawl.start()
        spent = crawl.run_round(1)
        assert spent == 1
        assert state.fatal_error == ""
        assert taostats.key_pool_status()[0]["disabled"] is True


class TestManualToggle:
    def _client(self, tmp_path, monkeypatch):
        monkeypatch.setenv("WALLET_LINK_SETTINGS", str(tmp_path / "settings.json"))
        return TestClient(main_module.app)

    def test_manual_disable_and_reenable_persist(self, tmp_path, monkeypatch):
        with self._client(tmp_path, monkeypatch) as client:
            first = client.post(
                "/api/settings/taostats/keys",
                json={"keys": [{"key": "key-A", "label": "A"}, {"key": "key-B", "label": "B"}]},
            ).json()
            key_a = first["items"][0]["id"]
            key_b = first["items"][1]["id"]

            disabled = client.post(
                "/api/settings/taostats/keys",
                json={
                    "keys": [
                        {"id": key_a, "label": "A", "disabled": True, "disabled_reason": "本月额度已用完"},
                        {"id": key_b, "label": "B"},
                    ]
                },
            ).json()
            assert disabled["items"][0]["disabled"] is True
            assert disabled["items"][0]["disabled_reason"] == "本月额度已用完"
            assert disabled["items"][1]["disabled"] is False
            assert settings_store.load_api_keys()[0]["disabled"] is True

            reenabled = client.post(
                "/api/settings/taostats/keys",
                json={
                    "keys": [
                        {"id": key_a, "label": "A", "disabled": False},
                        {"id": key_b, "label": "B"},
                    ]
                },
            ).json()
            assert reenabled["items"][0]["disabled"] is False
            assert settings_store.load_api_keys()[0]["disabled"] is False

    def test_frontend_has_disable_toggle(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        js = (root / "app" / "static" / "app.js").read_text(encoding="utf-8")
        css = (root / "app" / "static" / "styles.css").read_text(encoding="utf-8")
        assert "data-keypool-toggle" in js
        assert "disabled: Boolean(item.disabled)" in js
        assert ".keypool-row.off" in css
