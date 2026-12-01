"""子网排放比例调整推送回归测试（1.0.33）。

覆盖：
- SubnetEmissionWeights 五槽 u64 权重的 SCALE 解码与百分比换算；
- SN72 真实链上值生成与用户示例一致的 Emission split changed 摘要；
- 模拟信号目录包含“子网排放比例调整”；
- 状态差分：首次只建基线不推送，变化才推送，重复调用幂等；
- 权重快照落库后可回读，供下一次差分取旧值。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.event_monitor.chain import (
    EMISSION_WEIGHT_ONE,
    ChainCollector,
    _decode_emission_weights,
    _emission_split_summary,
    _emission_weight_percent,
)
from app.event_monitor.rules import load_rules, load_simulation_signals
from app.event_monitor.storage import Store

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "app" / "event_monitor" / "config" / "event_rules.json"

# 2026-12-02 从 Finney RPC 读取的 SN72 真实存储值：owner 20% / validators 47% / miners 33%。
SN72_CURRENT_RAW = (
    "0x14000000000000000000000000000000003333333333333333"
    "cc387172bf43517800945b5a0d897b54"
)


def _parts(percent: int) -> int:
    return int(EMISSION_WEIGHT_ONE * percent / 100)


class EmissionSplitDecodingTests(unittest.TestCase):
    def test_decode_real_chain_value(self) -> None:
        weights = _decode_emission_weights(SN72_CURRENT_RAW)
        self.assertEqual(
            weights,
            [0, 0, 3689348814741910323, 8669785247202752716, 6087610011764888576],
        )
        self.assertEqual([_emission_weight_percent(value) for value in weights], [0, 0, 20, 47, 33])

    def test_summary_matches_user_example(self) -> None:
        previous = [0, 0, _parts(33), _parts(15), _parts(52)]
        current = _decode_emission_weights(SN72_CURRENT_RAW)
        self.assertEqual(
            _emission_split_summary(72, previous, current),
            "SN72 Emission split changed：owner 33% → 20% · validators 15% → 47% · miners 52% → 33%",
        )

    def test_burn_and_recycle_changes_are_appended(self) -> None:
        previous = [0, 0, _parts(20), _parts(47), _parts(33)]
        current = [_parts(5), _parts(2), _parts(20), _parts(47), _parts(26)]
        summary = _emission_split_summary(72, previous, current)
        self.assertIn("burn 0% → 5%", summary)
        self.assertIn("recycle 0% → 2%", summary)

    def test_malformed_values_return_none(self) -> None:
        self.assertIsNone(_decode_emission_weights(None))
        self.assertIsNone(_decode_emission_weights("not-hex"))
        self.assertIsNone(_decode_emission_weights("0x00"))

    def test_simulation_signal_registered(self) -> None:
        signals = {item["id"]: item for item in load_simulation_signals(RULES_PATH)}
        signal = signals["subnet_emission_weights_changed"]
        self.assertEqual(signal["event_type"], "排放比例调整")
        self.assertEqual(signal["event_name"], "SubtensorModule.SubnetEmissionWeightsSet")
        self.assertIn("SN{netuid}", signal["summary"])


class EmissionSplitPushTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules, _ = load_rules(RULES_PATH)

    def _collector(self, store: Store, published: list) -> ChainCollector:
        return ChainCollector(
            url="unused", network="finney", store=store, rules=self.rules,
            publish=lambda event, change: published.append((event, change)),
            status=lambda *args: None,
        )

    def test_change_event_has_netuid_and_before_after_split(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            published: list = []
            collector = self._collector(store, published)
            previous_weights = [0, 0, _parts(33), _parts(15), _parts(52)]
            current_weights = _decode_emission_weights(SN72_CURRENT_RAW)
            record = {
                "netuid": 72,
                "emission_weights": current_weights,
                "block_hash": "0x" + "c" * 64,
            }
            previous = {
                "emission_weights": previous_weights,
                "emission_weights_observed_at": "2026-12-01T00:00:00.000Z",
            }
            collector._emit_emission_weights_change(record, previous, 9635000)

            self.assertEqual(len(published), 1)
            event, change = published[0]
            self.assertEqual(change, "discovered")
            self.assertEqual(event["event_type"], "排放比例调整")
            self.assertEqual(event["event_name"], "SubtensorModule.SubnetEmissionWeightsSet")
            self.assertEqual(event["netuid"], 72)
            self.assertIn("SN72", event["summary"])
            self.assertEqual(
                event["details"]["previous_split"],
                {"owner": 33, "validators": 15, "miners": 52},
            )
            self.assertEqual(
                event["details"]["current_split"],
                {"owner": 20, "validators": 47, "miners": 33},
            )
            self.assertEqual(event["details"]["detection_method"], "state_diff")

            # 同一区块同一权重重复调用不得重复推送。
            collector._emit_emission_weights_change(record, previous, 9635000)
            self.assertEqual(len(published), 1)

    def test_sync_background_baseline_then_change(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            published: list = []
            collector = self._collector(store, published)
            old_weights = [0, 0, _parts(33), _parts(15), _parts(52)]
            base = {
                "netuid": 72,
                "enabled": True,
                "emission_enabled": True,
                "emission_weights": old_weights,
                "registration_block": 1,
                "block_hash": "0x" + "a" * 64,
            }
            with patch(
                "app.event_monitor.chain._scan_trading_states_http",
                return_value=([base], 9630000),
            ):
                collector._sync_trading_background("unused")
            self.assertEqual(published, [])
            self.assertEqual(store.get_trading_state("finney", 72)["emission_weights"], old_weights)

            current = _decode_emission_weights(SN72_CURRENT_RAW)
            changed = {**base, "emission_weights": current, "block_hash": "0x" + "b" * 64}
            with patch(
                "app.event_monitor.chain._scan_trading_states_http",
                return_value=([changed], 9635000),
            ):
                collector._sync_trading_background("unused")
            self.assertEqual(len(published), 1)
            self.assertEqual(published[0][0]["event_type"], "排放比例调整")
            self.assertEqual(store.get_trading_state("finney", 72)["emission_weights"], current)


if __name__ == "__main__":
    unittest.main()
