"""主网区块活性重点监控回归测试（1.0.49）。

覆盖：
- 首次观察只建基线，不推送；
- 连续超阈值无新块推「全网 主网区块停止出块」，幂等不重复；
- 高度恢复增长推「全网 主网区块已恢复出块」重点事件（priority_level=2、netuid=0）；
- 正常出块不推送；链回退（重组）不误报；
- 开关关闭不推送、重新开启重建基线不把历史停块误报为恢复；
- 事件经 Store._decode_event 后仍带 priority_level=2（前端「· 重点」依赖）；
- 模拟信号登记、netuid_required=false、priority_level=2；
- 系统设置开关接口与设置页开关到位。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.event_monitor.chain import (
    MAINNET_BLOCK_CURSOR,
    MAINNET_BLOCK_EVENT_TYPE,
    MAINNET_BLOCK_HALT_EVENT_NAME,
    MAINNET_BLOCK_RESUME_EVENT_NAME,
    MAINNET_BLOCK_SETTINGS_CURSOR,
    MAINNET_BLOCK_STALL_SECONDS,
    ChainCollector,
    _mainnet_block_liveness_step,
)
from app.event_monitor.rules import load_rules, load_simulation_signals
from app.event_monitor.storage import Store

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "app" / "event_monitor" / "config" / "event_rules.json"
T0 = 1_700_000_000.0
ISO0 = datetime.fromtimestamp(T0, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _iso(offset: float) -> str:
    return datetime.fromtimestamp(T0 + offset, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class MainnetBlockLivenessStepTests(unittest.TestCase):
    def test_first_observation_only_builds_baseline(self) -> None:
        cursor, event = _mainnet_block_liveness_step(
            None, 9833943, T0, ISO0, network="finney", enabled=True
        )
        self.assertIsNone(event)
        self.assertEqual(cursor["last_height"], 9833943)
        self.assertEqual(cursor["last_advance_at"], ISO0)
        self.assertFalse(cursor["halted"])
        self.assertTrue(cursor["enabled"])

    def test_stall_after_threshold_then_idempotent(self) -> None:
        cursor = {
            "enabled": True, "last_height": 9833943,
            "last_advance_at": ISO0, "halted": False, "stall_started_at": None,
        }
        # 未到阈值：不推送
        next_cursor, event = _mainnet_block_liveness_step(
            cursor, 9833943, T0 + MAINNET_BLOCK_STALL_SECONDS - 1, _iso(MAINNET_BLOCK_STALL_SECONDS - 1),
            network="finney", enabled=True,
        )
        self.assertIsNone(event)
        self.assertFalse(next_cursor["halted"])

        # 到阈值：推停块告警
        next_cursor, event = _mainnet_block_liveness_step(
            cursor, 9833943, T0 + MAINNET_BLOCK_STALL_SECONDS, _iso(MAINNET_BLOCK_STALL_SECONDS),
            network="finney", enabled=True,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["event_name"], MAINNET_BLOCK_HALT_EVENT_NAME)
        self.assertEqual(event["event_type"], MAINNET_BLOCK_EVENT_TYPE)
        self.assertEqual(event["netuid"], 0)
        self.assertTrue(event["summary"].startswith("全网 主网区块停止出块"))
        self.assertIn("无单一子网编号", event["summary"])
        self.assertNotIn("SN待定", event["summary"])
        self.assertEqual(event["details"]["priority_level"], 2)
        self.assertTrue(event["details"]["network_wide"])
        self.assertTrue(next_cursor["halted"])
        self.assertEqual(next_cursor["stall_started_at"], ISO0)

        # 已停块：重复巡检幂等
        again_cursor, again_event = _mainnet_block_liveness_step(
            next_cursor, 9833943, T0 + MAINNET_BLOCK_STALL_SECONDS + 60, _iso(MAINNET_BLOCK_STALL_SECONDS + 60),
            network="finney", enabled=True,
        )
        self.assertIsNone(again_event)
        self.assertEqual(again_cursor, next_cursor)

    def test_resume_emits_priority_event_once(self) -> None:
        stalled = {
            "enabled": True, "last_height": 9833943,
            "last_advance_at": ISO0, "halted": True, "stall_started_at": ISO0,
        }
        cursor, event = _mainnet_block_liveness_step(
            stalled, 9833944, T0 + 18000, _iso(18000), network="finney", enabled=True
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["event_name"], MAINNET_BLOCK_RESUME_EVENT_NAME)
        self.assertEqual(event["netuid"], 0)
        self.assertTrue(event["summary"].startswith("全网 主网区块已恢复出块"))
        self.assertIn("无单一子网编号", event["summary"])
        self.assertEqual(event["details"]["priority_level"], 2)
        self.assertEqual(event["details"]["height"], 9833944)
        self.assertEqual(event["details"]["stall_started_at"], ISO0)
        self.assertFalse(cursor["halted"])
        self.assertEqual(cursor["last_height"], 9833944)

        # 恢复后继续正常出块：不再推送
        next_cursor, next_event = _mainnet_block_liveness_step(
            cursor, 9833945, T0 + 18012, _iso(18012), network="finney", enabled=True
        )
        self.assertIsNone(next_event)
        self.assertFalse(next_cursor["halted"])

    def test_normal_advance_never_pushes(self) -> None:
        cursor = {
            "enabled": True, "last_height": 9833943,
            "last_advance_at": ISO0, "halted": False, "stall_started_at": None,
        }
        next_cursor, event = _mainnet_block_liveness_step(
            cursor, 9833944, T0 + 12, _iso(12), network="finney", enabled=True
        )
        self.assertIsNone(event)
        self.assertEqual(next_cursor["last_height"], 9833944)

    def test_reorg_does_not_false_alarm(self) -> None:
        cursor = {
            "enabled": True, "last_height": 9833943,
            "last_advance_at": ISO0, "halted": True, "stall_started_at": ISO0,
        }
        next_cursor, event = _mainnet_block_liveness_step(
            cursor, 9833940, T0 + 18000, _iso(18000), network="finney", enabled=True
        )
        self.assertIsNone(event)
        self.assertFalse(next_cursor["halted"])

    def test_disabled_rebuilds_baseline_without_event(self) -> None:
        stalled = {
            "enabled": True, "last_height": 9833943,
            "last_advance_at": ISO0, "halted": True, "stall_started_at": ISO0,
        }
        cursor, event = _mainnet_block_liveness_step(
            stalled, 9833944, T0 + 18000, _iso(18000), network="finney", enabled=False
        )
        self.assertIsNone(event)
        self.assertFalse(cursor["halted"])
        self.assertFalse(cursor["enabled"])
        # 重新开启：只建基线，不把关闭期间的恢复误报
        cursor2, event2 = _mainnet_block_liveness_step(
            cursor, 9833944, T0 + 18012, _iso(18012), network="finney", enabled=True
        )
        self.assertIsNone(event2)
        self.assertFalse(cursor2["halted"])
        self.assertTrue(cursor2["enabled"])


class MainnetBlockLivenessCollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules, _ = load_rules(RULES_PATH)

    def test_collector_publishes_halt_and_resume_and_decode_keeps_priority(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            published: list = []
            collector = ChainCollector(
                url="unused", network="finney", store=store, rules=self.rules,
                publish=lambda event, change: published.append((event, change)),
                status=lambda *args: None,
            )
            # 首次建基线
            collector._sync_mainnet_block_liveness(9833943)
            self.assertEqual(published, [])

            # 手动把基线时间往前拨到超过阈值，模拟停块
            store.set_collector_state(MAINNET_BLOCK_CURSOR, {
                "enabled": True, "last_height": 9833943,
                "last_advance_at": _iso(-MAINNET_BLOCK_STALL_SECONDS - 10),
                "halted": False, "stall_started_at": None,
            })
            collector._sync_mainnet_block_liveness(9833943)
            self.assertEqual(len(published), 1)
            halt_event, change = published[0]
            self.assertEqual(change, "discovered")
            self.assertEqual(halt_event["event_name"], MAINNET_BLOCK_HALT_EVENT_NAME)
            self.assertEqual(halt_event["priority_level"], 2)

            # 恢复出块
            collector._sync_mainnet_block_liveness(9833944)
            self.assertEqual(len(published), 2)
            resume_event = published[1][0]
            self.assertEqual(resume_event["event_name"], MAINNET_BLOCK_RESUME_EVENT_NAME)
            self.assertEqual(resume_event["priority_level"], 2)

            # 经过 Store 读取后 priority_level 仍为 2（前端「· 重点」依赖）
            listed = store.list_events({"network": "finney", "event_type": MAINNET_BLOCK_EVENT_TYPE})
            self.assertEqual(len(listed), 2)
            by_name = {item["event_name"]: item for item in listed}
            self.assertEqual(by_name[MAINNET_BLOCK_RESUME_EVENT_NAME]["priority_level"], 2)
            self.assertEqual(by_name[MAINNET_BLOCK_HALT_EVENT_NAME]["priority_level"], 2)

    def test_setting_off_suppresses_events(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            store.set_collector_state(MAINNET_BLOCK_SETTINGS_CURSOR, {"enabled": False})
            published: list = []
            collector = ChainCollector(
                url="unused", network="finney", store=store, rules=self.rules,
                publish=lambda event, change: published.append((event, change)),
                status=lambda *args: None,
            )
            collector._sync_mainnet_block_liveness(9833943)
            collector._sync_mainnet_block_liveness(9833943)
            self.assertEqual(published, [])


class MainnetBlockLivenessWiringTests(unittest.TestCase):
    def test_simulation_signals_registered(self) -> None:
        signals = {item["id"]: item for item in load_simulation_signals(RULES_PATH)}
        for signal_id, name in (
            ("mainnet_block_halted", MAINNET_BLOCK_HALT_EVENT_NAME),
            ("mainnet_block_resumed", MAINNET_BLOCK_RESUME_EVENT_NAME),
        ):
            signal = signals[signal_id]
            self.assertEqual(signal["event_type"], MAINNET_BLOCK_EVENT_TYPE)
            self.assertEqual(signal["event_name"], name)
            self.assertIs(signal.get("netuid_required"), False)
            self.assertEqual(signal.get("priority_level"), 2)
            self.assertIn("全网", signal["summary"])
            self.assertNotIn("{netuid}", signal["summary"])

    def test_settings_endpoint_and_toggle_wired(self) -> None:
        server_src = (ROOT / "app" / "event_monitor" / "server.py").read_text(encoding="utf-8")
        js_src = (ROOT / "app" / "static" / "event-monitor" / "app.js").read_text(encoding="utf-8")
        self.assertIn("/api/settings/mainnet-block-monitor", server_src)
        self.assertIn('blockToggle.id = "mainnet-block-monitor-toggle"', js_src)
        self.assertIn("/event-api/settings/mainnet-block-monitor", js_src)
        self.assertIn("MAINNET_BLOCK_SETTINGS_CURSOR", server_src)

    def test_poll_once_calls_liveness_check(self) -> None:
        chain_src = (ROOT / "app" / "event_monitor" / "chain.py").read_text(encoding="utf-8")
        self.assertIn("self._sync_mainnet_block_liveness(target)", chain_src)


if __name__ == "__main__":
    unittest.main()
