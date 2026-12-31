"""主网 RPC 节点自动切换回归测试（1.0.50）。

覆盖：
- 官方三节点顺序（Finney 主入口 → 主网 Archive → 主网 Lite）与自定义节点；
- HTTP 健康检查解析、失败计数达阈值自动切换、不自动回切、备用也故障继续轮换；
- 设置持久化跨重启读回、手动切换与恢复默认、自动切换开关；
- 传输类故障与业务错误区分，避免 UnknownBlock 误触发切换；
- 共享网关原地 switch_url、不新建第二条主链连接（规则 13）；
- 本地索引游标使用固定逻辑键，切节点不分裂且继承旧游标；
- 全网级「全网 RPC 节点已切换」重点事件格式与模拟信号；
- 系统设置接口 GET/PUT /event-api/settings/rpc-endpoints。
"""
from __future__ import annotations

import io
import json
import unittest
from pathlib import Path
from urllib.error import URLError

from app import rpc_failover
from app import settings_store
from app.db import ChainCursor, Database
from app.event_monitor.chain import (
    RPC_SWITCH_EVENT_NAME,
    RPC_SWITCH_EVENT_TYPE,
    ChainCollector,
    rpc_switch_event,
)
from app.event_monitor.rules import load_simulation_signals
from app.event_monitor.runtime import settings_from_env
from app.event_monitor.storage import Store
from app.service import LinkService
from app.shared_chain import (
    SharedChainGateway,
    SharedChainResetError,
    SharedChainTimeoutError,
    is_transport_error,
)

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "app" / "event_monitor" / "config" / "event_rules.json"
ARCHIVE = "wss://archive.chain.opentensor.ai:443"
LITE = "wss://lite.chain.opentensor.ai:443"


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args) -> None:
        return None


class RpcFailoverCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = __import__("tempfile").TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._settings = Path(self._tmp.name) / "settings.json"
        self._orig_settings_path = settings_store.settings_path
        settings_store.settings_path = lambda: self._settings
        self.addCleanup(
            setattr, settings_store, "settings_path", self._orig_settings_path
        )
        self._probe = rpc_failover.probe_rpc_url
        self.addCleanup(setattr, rpc_failover, "probe_rpc_url", self._probe)
        rpc_failover.probe_rpc_url = lambda url, **kwargs: {
            "ok": True, "url": url, "height": 9833943, "error": "", "checked_at": 0.0,
        }

    def test_official_candidates_order(self) -> None:
        manager = rpc_failover.RpcFailoverManager()
        self.assertEqual(
            manager.candidate_urls(),
            [rpc_failover.DEFAULT_RPC_URL, ARCHIVE, LITE],
        )
        self.assertEqual(manager.active_url, rpc_failover.DEFAULT_RPC_URL)
        self.assertEqual(manager.endpoint_info(ARCHIVE)["label"], "主网 Archive")

    def test_probe_rpc_url_parses_height_and_errors(self) -> None:
        # 本例直接验证真实探测函数，先恢复 setUp 里的打桩
        rpc_failover.probe_rpc_url = self._probe
        opened = []

        def fake_open(request, *, timeout):
            opened.append((request.full_url, timeout))
            return _FakeResponse({"jsonrpc": "2.0", "id": 1, "result": {"number": "0x960d97"}})

        orig = rpc_failover.open_direct
        rpc_failover.open_direct = fake_open
        try:
            result = rpc_failover.probe_rpc_url(ARCHIVE)
        finally:
            rpc_failover.open_direct = orig
        self.assertTrue(result["ok"])
        self.assertEqual(result["height"], int("0x960d97", 16))
        self.assertEqual(opened[0][0], "https://archive.chain.opentensor.ai:443")

        def fail_open(request, *, timeout):
            raise URLError("connection refused")

        rpc_failover.open_direct = fail_open
        try:
            failed = rpc_failover.probe_rpc_url(ARCHIVE)
        finally:
            rpc_failover.open_direct = orig
        self.assertFalse(failed["ok"])
        self.assertIn("connection refused", failed["error"])

    def test_failover_to_archive_then_lite_without_auto_return(self) -> None:
        switches = []
        manager = rpc_failover.RpcFailoverManager(on_switch=switches.append)
        first = manager.record_failure(rpc_failover.DEFAULT_RPC_URL, "502 Bad Gateway")
        self.assertIsNone(first)
        decision = manager.record_failure(rpc_failover.DEFAULT_RPC_URL, "502 Bad Gateway")
        self.assertIsNotNone(decision)
        self.assertTrue(decision["changed"])
        self.assertFalse(decision["manual"])
        self.assertEqual(manager.active_url, ARCHIVE)
        self.assertEqual(decision["to_label"], "主网 Archive")
        self.assertEqual(len(switches), 1)

        # 原节点恢复后不自动回切（用户确认口径）
        manager.record_success(rpc_failover.DEFAULT_RPC_URL)
        self.assertEqual(manager.active_url, ARCHIVE)

        # 切换冷却期内不会马上再次切换
        manager.record_failure(ARCHIVE, "timeout")
        self.assertIsNone(manager.record_failure(ARCHIVE, "timeout"))
        self.assertEqual(manager.active_url, ARCHIVE)

        # 冷却结束后备用节点也故障 → 继续轮换到 Lite
        manager._cooldown_until = 0.0
        second = manager.record_failure(ARCHIVE, "timeout")
        self.assertIsNotNone(second)
        self.assertEqual(manager.active_url, LITE)

    def test_persistence_and_manual_controls(self) -> None:
        manager = rpc_failover.RpcFailoverManager()
        manager.add_custom_url("wss://my-node.example:443")
        decision = manager.switch_to(ARCHIVE, reason="手动验证")
        self.assertTrue(decision["manual"])
        self.assertEqual(manager.active_url, ARCHIVE)
        manager.set_enabled(False)

        reloaded = rpc_failover.RpcFailoverManager()
        self.assertEqual(reloaded.active_url, ARCHIVE)
        # 1.0.51：服务重启时即使带着默认配置地址启动，也要保持上次手动选定的节点。
        restarted = rpc_failover.RpcFailoverManager(initial_url=rpc_failover.DEFAULT_RPC_URL)
        self.assertEqual(restarted.active_url, ARCHIVE)
        self.assertIn("wss://my-node.example:443", reloaded.candidate_urls())
        self.assertFalse(reloaded.enabled)
        self.assertTrue(reloaded.set_enabled(True)["enabled"])

        reloaded.reset_default()
        self.assertEqual(reloaded.active_url, rpc_failover.DEFAULT_RPC_URL)
        self.assertEqual(reloaded.endpoint_info(ARCHIVE)["kind"], "official")

        # 配置里显式给出非内置节点时，自动登记为自定义候选而不是丢掉。
        self._settings.unlink(missing_ok=True)
        custom_restart = rpc_failover.RpcFailoverManager(initial_url="wss://env-node.example:443")
        self.assertEqual(custom_restart.active_url, "wss://env-node.example:443")
        self.assertIn("wss://env-node.example:443", custom_restart.candidate_urls())

        with self.assertRaises(ValueError):
            reloaded.add_custom_url("ftp://invalid")
        with self.assertRaises(ValueError):
            reloaded.add_custom_url(ARCHIVE)
        reloaded.remove_custom_url("wss://my-node.example:443")
        self.assertNotIn("wss://my-node.example:443", reloaded.candidate_urls())

    def test_transport_error_classification(self) -> None:
        self.assertTrue(is_transport_error(TimeoutError("timed out")))
        self.assertTrue(is_transport_error(RuntimeError("502 Bad Gateway")))
        self.assertTrue(is_transport_error(RuntimeError("HTTP 503 Service Unavailable")))
        self.assertTrue(is_transport_error(OSError("connection reset")))
        self.assertTrue(is_transport_error(RuntimeError("Upstream overloaded")))
        self.assertFalse(is_transport_error(RuntimeError("UnknownBlock: State already discarded")))
        # 1.0.52：区块哈希含 "503" 片段的业务报错不能被当成 HTTP 503。
        self.assertFalse(
            is_transport_error(
                RuntimeError(
                    "State discarded for 0x78e71bc3d6dbc9ef0f9350c42bf5b8e93a5bbb3cc135a35a5fbf45032905513b. "
                    "This indicates the block is too old, and you should instead make this request using an archive node."
                )
            )
        )
        # 网关内部重置/超时自己抛出的异常不算节点又坏了一次，避免重复计数。
        self.assertFalse(is_transport_error(SharedChainResetError("shared chain reset: operation timeout after 120s")))
        self.assertFalse(is_transport_error(SharedChainTimeoutError("shared chain operation timed out after 30s")))

    def test_shared_gateway_switch_url_in_place(self) -> None:
        created = []

        class _FakeClient:
            def __init__(self, url):
                self.url = url

            async def initialize(self) -> None:
                return None

            async def close(self) -> None:
                return None

        def factory() -> _FakeClient:
            client = _FakeClient("fake")
            created.append(client)
            return client

        gateway = SharedChainGateway(rpc_failover.DEFAULT_RPC_URL, client_factory=factory)
        self.addCleanup(gateway.close)
        stats = gateway.switch_url(ARCHIVE, reason="test failover")
        self.assertEqual(stats["url"], ARCHIVE)
        self.assertEqual(stats["switches"], 1)
        self.assertTrue(stats["running"])
        gateway.stats()
        self.assertEqual(gateway.url, ARCHIVE)

    def test_chain_collector_set_url_updates_both_ws_and_http(self) -> None:
        store = Store(Path(self._tmp.name) / "events.db")
        collector = ChainCollector(
            url=rpc_failover.DEFAULT_RPC_URL, network="finney", store=store,
            rules={}, publish=lambda *a, **k: None, status=lambda *a, **k: None,
        )
        collector.set_url(ARCHIVE)
        self.assertEqual(collector.url, ARCHIVE)
        self.assertIsNone(collector.substrate)

    def test_rpc_switch_event_is_global_priority(self) -> None:
        event = rpc_switch_event(
            {
                "from": rpc_failover.DEFAULT_RPC_URL,
                "to": ARCHIVE,
                "from_label": "Finney 主入口",
                "to_label": "主网 Archive",
                "reason": "502 Bad Gateway",
                "manual": False,
            },
            network="finney",
        )
        self.assertEqual(event["event_name"], RPC_SWITCH_EVENT_NAME)
        self.assertEqual(event["event_type"], RPC_SWITCH_EVENT_TYPE)
        self.assertEqual(event["netuid"], 0)
        self.assertTrue(event["summary"].startswith("全网 RPC 节点已切换"))
        self.assertIn("主网 Archive", event["summary"])
        self.assertIn("协议级变更，无单一子网编号", event["summary"])
        self.assertNotIn("SN待定", event["summary"])
        self.assertEqual(event["details"]["priority_level"], 2)
        self.assertTrue(event["details"]["network_wide"])

        store = Store(Path(self._tmp.name) / "switch_events.db")
        stored, created = store.create_event(event)
        self.assertTrue(created)
        self.assertEqual(stored["priority_level"], 2)
        self.assertEqual(stored["netuid"], 0)

    def test_simulation_signal_registered(self) -> None:
        signals = load_simulation_signals(RULES_PATH)
        item = next((s for s in signals if s["id"] == "rpc_endpoint_switched"), None)
        self.assertIsNotNone(item)
        self.assertFalse(item["netuid_required"])
        self.assertEqual(item["priority_level"], 2)
        self.assertEqual(item["event_name"], RPC_SWITCH_EVENT_NAME)

    def test_cursor_key_is_stable_across_rpc_switch(self) -> None:
        database = Database(Path(self._tmp.name) / "wallet_link.db")
        self.addCleanup(database.engine.dispose)
        database.initialize()
        with database.session() as db:
            db.add(ChainCursor(
                rpc_url=rpc_failover.DEFAULT_RPC_URL,
                last_block=9833943,
                last_hash="0xabc",
            ))
            db.commit()
        service = LinkService(database, rpc_failover.DEFAULT_RPC_URL)
        with database.session() as db:
            cursor = service._load_chain_cursor(db)
            self.assertEqual(cursor.rpc_url, rpc_failover.CHAIN_CURSOR_KEY)
            self.assertEqual(cursor.last_block, 9833943)
            db.commit()
        service.set_rpc_url(ARCHIVE)
        with database.session() as db:
            cursor = service._load_chain_cursor(db)
            self.assertEqual(cursor.rpc_url, rpc_failover.CHAIN_CURSOR_KEY)
            self.assertEqual(cursor.last_block, 9833943)
            self.assertEqual(db.query(ChainCursor).count(), 2)


class RpcFailoverApiTests(unittest.TestCase):
    def test_settings_get_and_put_endpoints(self) -> None:
        from fastapi.testclient import TestClient
        import app.main as main_module

        tmp = __import__("tempfile").TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings_file = Path(tmp.name) / "settings.json"
        event_db = Path(tmp.name) / "event_monitor.db"
        wallet_db = Path(tmp.name) / "wallet_link.db"

        orig_settings_path = settings_store.settings_path
        orig_manager = rpc_failover._manager
        orig_config_rpc = main_module.CONFIG.rpc_url
        orig_main = {
            name: getattr(main_module, name)
            for name in (
                "DATABASE", "SERVICE", "EVENT_MONITOR_ENABLED", "SEED_BOOKS_ENABLED",
                "BUILTIN_ADDRESSES_ENABLED", "AUTO_EXCHANGE_SYNC_ENABLED",
                "AUTO_SUBNET_OWNER_SYNC_ENABLED", "LOCAL_AUTO_SCAN_ENABLED",
            )
        }
        settings_store.settings_path = lambda: settings_file
        manager = rpc_failover.RpcFailoverManager()
        manager.set_on_switch(main_module._apply_rpc_switch)
        rpc_failover._manager = manager
        probed = {"ok": True, "url": "", "height": 9833943, "error": "", "checked_at": 0.0}

        def fake_probe(url, **kwargs):
            return {**probed, "url": url}

        orig_probe = rpc_failover.probe_rpc_url
        rpc_failover.probe_rpc_url = fake_probe

        def cleanup():
            settings_store.settings_path = orig_settings_path
            rpc_failover._manager = orig_manager
            rpc_failover.probe_rpc_url = orig_probe
            for name, value in orig_main.items():
                setattr(main_module, name, value)
            object.__setattr__(main_module.CONFIG, "rpc_url", orig_config_rpc)

        self.addCleanup(cleanup)

        database = Database(wallet_db)
        service = LinkService(database, main_module.CONFIG.rpc_url)
        patches = [
            ("DATABASE", database),
            ("SERVICE", service),
            ("EVENT_MONITOR_ENABLED", True),
            ("SEED_BOOKS_ENABLED", False),
            ("BUILTIN_ADDRESSES_ENABLED", False),
            ("AUTO_EXCHANGE_SYNC_ENABLED", False),
            ("AUTO_SUBNET_OWNER_SYNC_ENABLED", False),
            ("LOCAL_AUTO_SCAN_ENABLED", False),
        ]
        for name, value in patches:
            setattr(main_module, name, value)
        orig_env = {
            key: __import__("os").environ.get(key)
            for key in ("WALLET_LINK_EVENT_CHAIN_ENABLED", "WALLET_LINK_EVENT_GITHUB_ENABLED", "WALLET_LINK_EVENT_DB")
        }
        __import__("os").environ["WALLET_LINK_EVENT_CHAIN_ENABLED"] = "0"
        __import__("os").environ["WALLET_LINK_EVENT_GITHUB_ENABLED"] = "0"
        __import__("os").environ["WALLET_LINK_EVENT_DB"] = str(event_db)

        def restore_env():
            for key, value in orig_env.items():
                if value is None:
                    __import__("os").environ.pop(key, None)
                else:
                    __import__("os").environ[key] = value
            main_module.EVENT_MONITOR.stop()
            database.engine.dispose()

        self.addCleanup(restore_env)

        with TestClient(main_module.app) as client:
            get = client.get("/event-api/settings/rpc-endpoints?probe=1")
            self.assertEqual(get.status_code, 200)
            data = get.json()
            self.assertEqual(data["active_url"], rpc_failover.DEFAULT_RPC_URL)
            self.assertEqual(len(data["endpoints"]), 3)
            self.assertTrue(data["endpoints"][0]["active"])

            switched = client.put(
                "/event-api/settings/rpc-endpoints", json={"url": ARCHIVE}
            )
            self.assertEqual(switched.status_code, 200)
            body = switched.json()
            self.assertEqual(body["active_url"], ARCHIVE)
            self.assertTrue(body["switch"]["manual"])
            self.assertEqual(body["switch"]["from_label"], "Finney 主入口")
            self.assertEqual(body["switch"]["to_label"], "主网 Archive")
            self.assertEqual(service.rpc_url, ARCHIVE)
            self.assertEqual(main_module.CONFIG.rpc_url, ARCHIVE)
            events = client.get("/event-api/events?limit=50").json()
            switched_events = [
                item for item in events.get("events", [])
                if item.get("event_name") == RPC_SWITCH_EVENT_NAME
            ]
            self.assertTrue(switched_events)
            self.assertEqual(switched_events[0]["priority_level"], 2)

            disabled = client.put(
                "/event-api/settings/rpc-endpoints", json={"enabled": False}
            )
            self.assertEqual(disabled.status_code, 200)
            self.assertFalse(disabled.json()["enabled"])

            bad = client.put(
                "/event-api/settings/rpc-endpoints", json={"custom_url": "ftp://bad"}
            )
            self.assertEqual(bad.status_code, 400)

            reset = client.put(
                "/event-api/settings/rpc-endpoints", json={"reset_default": True}
            )
            self.assertEqual(reset.status_code, 200)
            self.assertEqual(reset.json()["active_url"], rpc_failover.DEFAULT_RPC_URL)
