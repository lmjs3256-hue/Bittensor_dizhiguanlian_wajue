"""全网做空机制上线监控回归测试（1.0.35）。

覆盖：
- 多候选存储名探测：全不存在返回 None（未上线），任一命中返回 SCALE bool；
- 状态差分：未上线/首次观察只建基线，false→true 推送一次，重复巡检幂等；
- 全网事件摘要带「全网」说明、无 SN 编号，details 保留检测方式；
- 模拟信号登记且 netuid_required=false，前端面板可无子网编号推送测试。
"""
from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.event_monitor.chain import (
    SHORTS_ENABLED_CURSOR,
    SHORTS_ENABLED_EVENT_NAME,
    SHORTS_ENABLED_STORAGE_CANDIDATES,
    ChainCollector,
    _scan_shorts_enabled_http,
)
from app.event_monitor.rules import load_rules, load_simulation_signals
from app.event_monitor.storage import Store

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "app" / "event_monitor" / "config" / "event_rules.json"


def _scale_bool(value: bool) -> str:
    return "0x" + ("01" if value else "00")


class ShortsStorageProbeTests(unittest.TestCase):
    def test_candidates_exist_and_first_is_official_name(self) -> None:
        self.assertEqual(SHORTS_ENABLED_STORAGE_CANDIDATES[0], "ShortsEnabled")
        self.assertGreaterEqual(len(SHORTS_ENABLED_STORAGE_CANDIDATES), 2)

    def test_pr3379_lending_switch_is_probed_with_its_own_pallet(self) -> None:
        """1.0.42：PR #3379 的正式开关在 Lending pallet，不能只查 SubtensorModule。

        若仍按 SubtensorModule 拼 key，做空上线后巡检会一直看不到开关翻转。
        """

        from app.event_monitor.chain import _twox128

        official = "Lending.IsShortingEnabled"
        self.assertIn(official, SHORTS_ENABLED_STORAGE_CANDIDATES)
        expected = "0x" + (_twox128(b"Lending") + _twox128(b"IsShortingEnabled")).hex()

        def rpc(method: str, params: list) -> str | None:
            return _scale_bool(True) if params[0] == expected else None

        enabled, storage = _scan_shorts_enabled_http(rpc, "0x" + "d" * 64)
        self.assertTrue(enabled)
        self.assertEqual(storage, official)

    def test_all_absent_returns_none(self) -> None:
        enabled, storage = _scan_shorts_enabled_http(lambda *args: None, "0x" + "a" * 64)
        self.assertIsNone(enabled)
        self.assertIsNone(storage)

    def test_first_hit_wins(self) -> None:
        def rpc(method: str, params: list) -> str | None:
            key = params[0]
            # 第二个候选名命中 true，第一个不存在。
            from app.event_monitor.chain import _twox128
            second = "0x" + (
                _twox128(b"SubtensorModule")
                + _twox128(SHORTS_ENABLED_STORAGE_CANDIDATES[1].encode())
            ).hex()
            return _scale_bool(True) if key == second else None

        enabled, storage = _scan_shorts_enabled_http(rpc, "0x" + "b" * 64)
        self.assertTrue(enabled)
        self.assertEqual(storage, SHORTS_ENABLED_STORAGE_CANDIDATES[1])

    def test_rpc_error_is_skipped(self) -> None:
        def rpc(method: str, params: list) -> str:
            raise RuntimeError("rpc down")

        enabled, storage = _scan_shorts_enabled_http(rpc, "0x" + "c" * 64)
        self.assertIsNone(enabled)
        self.assertIsNone(storage)


class ShortsStateDiffTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules, _ = load_rules(RULES_PATH)

    def _collector(self, store: Store, published: list) -> ChainCollector:
        return ChainCollector(
            url="unused", network="finney", store=store, rules=self.rules,
            publish=lambda event, change: published.append((event, change)),
            status=lambda *args: None,
        )

    def _run(self, collector: ChainCollector, enabled: bool | None,
             storage: str | None, height: int) -> None:
        with patch(
            "app.event_monitor.chain._scan_trading_states_http",
            return_value=([], height, enabled, storage),
        ):
            collector._sync_trading_background("unused")

    def test_absent_then_baseline_then_launch(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            published: list = []
            collector = self._collector(store, published)

            # 主链还没有该存储：只建基线，不推送。
            self._run(collector, None, None, 9600000)
            self.assertEqual(published, [])
            self.assertEqual(store.get_cursor(SHORTS_ENABLED_CURSOR)["status"], "absent")

            # 首次读到 false：仍只建基线，避免把升级前存量当成新上线。
            self._run(collector, False, "ShortsEnabled", 9601000)
            self.assertEqual(published, [])

            # 治理翻转到 true：推送一次。
            self._run(collector, True, "ShortsEnabled", 9602000)
            self.assertEqual(len(published), 1)
            event, change = published[0]
            self.assertEqual(change, "discovered")
            self.assertEqual(event["event_type"], "做空机制")
            self.assertEqual(event["event_name"], SHORTS_ENABLED_EVENT_NAME)
            self.assertEqual(event["netuid"], 0)
            self.assertTrue(event["details"]["network_wide"])
            self.assertTrue(event["summary"].startswith("全网 做空机制已上线"))
            self.assertIn("无单一子网编号", event["summary"])
            self.assertNotIn("SN待定", event["summary"])

            # 重复巡检：幂等，不重复推送。
            self._run(collector, True, "ShortsEnabled", 9603000)
            self.assertEqual(len(published), 1)
            self.assertEqual(
                len(store.list_events({"network": "finney", "event_type": "做空机制"})), 1
            )

    def test_launch_event_only_once_across_restart(self) -> None:
        """重启后 cursor 已标记 enabled，不得再次推送。"""
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            published: list = []
            store.set_collector_state(SHORTS_ENABLED_CURSOR, {
                "enabled": True, "status": "observed", "storage": "ShortsEnabled",
                "event_id": "already-sent",
            })
            collector = self._collector(store, published)
            self._run(collector, True, "ShortsEnabled", 9604000)
            self.assertEqual(published, [])


class ShortsSimulationTests(unittest.TestCase):
    def test_signal_registered_without_netuid(self) -> None:
        signals = {item["id"]: item for item in load_simulation_signals(RULES_PATH)}
        signal = signals["shorts_enabled"]
        self.assertEqual(signal["event_type"], "做空机制")
        self.assertEqual(signal["event_name"], SHORTS_ENABLED_EVENT_NAME)
        self.assertIs(signal.get("netuid_required"), False)
        self.assertIn("全网", signal["summary"])
        self.assertNotIn("{netuid}", signal["summary"])


if __name__ == "__main__":
    unittest.main()
