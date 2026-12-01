"""事件监控生命周期回归测试（1.0.32）。

覆盖：
- 冷键交换“发起/重置/争议/清除”事件规则与补全；
- 身份事件解不出 netuid 时给出明确结论而不是永久停在“正在核验”；
- 所有 pending 事件都提交补全（不再因 netuid 缺失跳过）；
- 一次性历史回填：pending 身份事件重新核验、链上已发起冷键交换补推送。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.event_monitor.chain import (
    COLDKEY_SWAP_ANNOUNCE_RULE_IDS,
    ChainCollector,
    IDENTITY_NETUID_UNRESOLVED,
)
from app.event_monitor.rules import get_rule, load_rules
from app.event_monitor.storage import Store

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "app" / "event_monitor" / "config" / "event_rules.json"


class _Value:
    def __init__(self, value: Any, ss58_address: str | None = None) -> None:
        self.value = value
        self.ss58_address = ss58_address or str(value)


class _FakeSubstrate:
    def __init__(self, owners: list[tuple[Any, Any]] | None = None,
                 announcements: list[tuple[Any, Any]] | None = None) -> None:
        self.owners = owners or []
        self.announcements = announcements or []

    def query_map(self, **kwargs: Any):
        name = str(kwargs.get("storage_function") or "")
        if name == "SubnetOwner":
            return self.owners
        if name == "ColdkeySwapAnnouncements":
            return self.announcements
        return []

    def rpc_request(self, method: str, params: list[Any] | None = None):
        return {"parentHash": "0x" + "0" * 64}

    def get_block(self, height: int):
        return {"extrinsics": []}


class ColdkeySwapLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules, _ = load_rules(RULES_PATH)

    def _collector(self, store: Any) -> ChainCollector:
        return ChainCollector(
            url="unused", network="finney", store=store, rules=self.rules,
            publish=lambda *args: None, status=lambda *args: None,
        )

    def test_all_swap_lifecycle_rules_loaded(self) -> None:
        for name in ("ColdkeySwapAnnounced", "ColdkeySwapReset",
                     "ColdkeySwapDisputed", "ColdkeySwapCleared", "ColdkeySwapped"):
            rule = get_rule(self.rules, "SubtensorModule", name)
            self.assertIsNotNone(rule, f"缺少事件规则 {name}")
        self.assertEqual(len(COLDKEY_SWAP_ANNOUNCE_RULE_IDS), 4)

    def test_announcement_enrichment_links_project_owner_to_subnet(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector = self._collector(store)
            raw = {
                "raw_id": "finney:block:announce",
                "event_index": 1,
                "module": "SubtensorModule",
                "event_name": "ColdkeySwapAnnounced",
                "raw": {
                    "height": 100, "block_hash": "0x" + "b" * 64,
                    "module": "SubtensorModule", "event_name": "ColdkeySwapAnnounced",
                    "attributes": {"who": "5HK5714", "new_coldkey_hash": "0xabc"},
                },
            }
            event = collector._event_record(
                raw, "0x" + "b" * 64, 100, 497, "2026-11-29T01:19:00.000Z"
            )
            self.assertEqual(event["event_type"], "冷键交换")
            self.assertEqual(event["enrichment_status"], "pending")
            substrate = _FakeSubstrate(owners=[(_Value(10), _Value("5HK5714"))])
            enriched = collector.enrich_coldkey_swap_announcement(
                dict(event), event["block_hash"], substrate,
            )
            self.assertEqual(enriched["netuid"], 10)
            self.assertIn("SN10", enriched["summary"])
            self.assertIn("冷键交换已发起", enriched["summary"])
            self.assertEqual(enriched["details"]["affected_subnets"], [10])

    def test_announcement_without_owner_is_explicitly_unverified(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector = self._collector(store)
            event = {
                "event_id": "x", "netuid": None, "block_hash": "0x" + "c" * 64,
                "event_type": "冷键交换", "event_name": "SubtensorModule.ColdkeySwapAnnounced",
                "summary": "SN待定 项目方冷键交换已发起",
                "details": {
                    "rule_id": "coldkey_swap_announced",
                    "fields": {"who": "5UNKNOWN", "new_coldkey_hash": "0xabc"},
                },
            }
            enriched = collector.enrich_coldkey_swap_announcement(
                dict(event), event["block_hash"], _FakeSubstrate(),
            )
            self.assertEqual(enriched["enrichment_status"], "complete")
            self.assertIn("待核实", enriched["summary"])
            self.assertNotIn("正在定位", enriched["summary"])

    def test_swap_completion_uses_old_coldkey_as_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector = self._collector(store)
            event = {
                "event_id": "y", "netuid": None, "block_hash": "0x" + "d" * 64,
                "details": {
                    "rule_id": "coldkey_swapped",
                    "fields": {"old_coldkey": "5OLD", "new_coldkey": "5NEW"},
                },
            }
            # 事件块只认得旧冷键，新冷键尚未成为 owner。
            substrate = _FakeSubstrate(owners=[(_Value(34), _Value("5OLD"))])
            enriched = collector.enrich_coldkey_swap(
                dict(event), event["block_hash"], substrate,
            )
            self.assertEqual(enriched["netuid"], 34)
            self.assertIn("SN34", enriched["summary"])

    def test_summary_shows_masked_old_and_target_coldkeys(self) -> None:
        """1.0.33：冷键更换必须同时显示旧冷钥与目标冷钥，且一律头4+尾4掩码。"""
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector = self._collector(store)
            old = "5HK5714cfComgoVg9UfQswQHad6wJV4RnGvp6PQvTkLUUFt5"
            new = "5Dz3KtBgvqgDxFsJkfeMj6QdpDL2QfZsuZ75mcJy3xYoN24U"
            substrate = _FakeSubstrate(owners=[(_Value(10), _Value(old))])
            event = {
                "event_id": "masked", "netuid": 10, "block_hash": "0x" + "f" * 64,
                "details": {
                    "rule_id": "coldkey_swapped",
                    "fields": {"old_coldkey": old, "new_coldkey": new},
                },
            }
            enriched = collector.enrich_coldkey_swap(dict(event), event["block_hash"], substrate)
            summary = enriched["summary"]
            self.assertIn("旧冷钥 5HK5…UFt5", summary)
            self.assertIn("目标冷钥 5Dz3…N24U", summary)
            self.assertNotIn(old, summary)
            self.assertNotIn(new, summary)

            # 发起阶段链上只有新冷钥哈希，明文地址尚未上链；哈希同样头4+尾4显示。
            announce_event = {
                "event_id": "masked-announce", "netuid": 10, "block_hash": "0x" + "f" * 64,
                "details": {
                    "rule_id": "coldkey_swap_announced",
                    "fields": {"who": old, "new_coldkey_hash": "0x1234567890abcdef"},
                },
            }
            enriched = collector.enrich_coldkey_swap_announcement(
                dict(announce_event), announce_event["block_hash"], substrate,
            )
            summary = enriched["summary"]
            self.assertIn("旧冷钥 5HK5…UFt5", summary)
            self.assertIn("目标冷钥哈希 0x12…cdef", summary)
            self.assertNotIn("0x1234567890abcdef", summary)


class IdentityEnrichmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules, _ = load_rules(RULES_PATH)

    def test_identity_without_netuid_gets_explicit_conclusion(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector = ChainCollector(
                url="unused", network="finney", store=store, rules=self.rules,
                publish=lambda *args: None, status=lambda *args: None,
            )
            event = {
                "event_id": "z", "netuid": None, "block_number": 100,
                "block_hash": "0x" + "e" * 64,
                "event_name": "SubtensorModule.SubnetIdentitySet",
                "summary": "SN待定 子网身份信息已设置，正在核验变更内容",
                "details": {"rule_id": "subnet_identity_set", "fields": {}},
            }
            enriched = collector.enrich_identity_without_netuid(
                dict(event), event["block_hash"], _FakeSubstrate(),
            )
            self.assertEqual(enriched["enrichment_status"], "complete")
            self.assertIn(IDENTITY_NETUID_UNRESOLVED, enriched["summary"])
            self.assertNotIn("正在核验", enriched["summary"])
            self.assertTrue(enriched["details"]["identity_netuid_unresolved"])

    def test_pending_identity_events_are_listed_for_backfill(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            base = {
                "network": "finney", "source": "chain", "source_url": "",
                "event_type": "身份信息变更", "event_name": "SubtensorModule.SubnetIdentitySet",
                "event_at": "2026-12-01T14:11:48.001Z", "summary": "SN待定 正在核验",
                "details": {"rule_id": "subnet_identity_set", "fields": {}},
                "raw_data": {}, "block_number": 1, "block_hash": "0x" + "f" * 64,
                "event_index": 0, "chain_status": "observed",
                "enrichment_status": "pending", "confidence": "high",
            }
            store.process_chain_block(
                "finney", 1, "0x" + "f" * 64, "0x0", 497, [],
                [{**base, "event_id": "pending-1"}],
            )
            self.assertEqual([e["event_id"] for e in store.pending_identity_events("finney")],
                             ["pending-1"])


if __name__ == "__main__":
    unittest.main()
