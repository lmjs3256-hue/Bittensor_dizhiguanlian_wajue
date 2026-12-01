"""事件监控生命周期回归测试（1.0.32）。

覆盖：
- 冷键交换“发起/重置/争议/清除”事件规则与补全；
- 身份事件解不出 netuid 时给出明确结论而不是永久停在“正在核验”；
- 所有 pending 事件都提交补全（不再因 netuid 缺失跳过）；
- 一次性历史回填：pending 身份事件重新核验、链上已发起冷键交换补推送。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.event_monitor.chain import (
    COLDKEY_SWAP_ANNOUNCE_LEAD_BLOCKS,
    COLDKEY_SWAP_ANNOUNCE_RULE_IDS,
    ChainCollector,
    IDENTITY_NETUID_UNRESOLVED,
    announced_coldkey_from_block,
)
from app.event_monitor.address_monitor import mask_address
from app.event_monitor.rules import get_rule, load_rules
from app.event_monitor.storage import Store

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "app" / "event_monitor" / "config" / "event_rules.json"


class _Value:
    def __init__(self, value: Any, ss58_address: str | None = None) -> None:
        self.value = value
        self.ss58_address = ss58_address or str(value)


class _Extrinsic:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = value


def _announce_extrinsic(signer: str, new_coldkey: str) -> _Extrinsic:
    return _Extrinsic({
        "address": signer,
        "call": {
            "call_module": "SubtensorModule",
            "call_function": "announce_coldkey_swap_v2",
            "call_args": [{"name": "new_coldkey", "type": "AccountId",
                           "value": new_coldkey}],
        },
    })


class _FakeSubstrate:
    def __init__(self, owners: list[tuple[Any, Any]] | None = None,
                 announcements: list[tuple[Any, Any]] | None = None,
                 blocks: dict[int, list[Any]] | None = None) -> None:
        self.owners = owners or []
        self.announcements = announcements or []
        self.blocks = blocks or {}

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
        return {"extrinsics": self.blocks.get(int(height) or 0, [])}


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

            # 契约扩展：1.0.34 起公告事件优先从同区块 extrinsic 取明文目标冷钥；
            # 这里没有提供区块体，验证旧口径的哈希兜底仍然可用，不回退成空地址。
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

    def test_announcement_reads_target_coldkey_from_extrinsic(self) -> None:
        """1.0.34：事件只有哈希，明文目标冷钥在同区块 extrinsic 参数里。"""
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector = self._collector(store)
            old = "5GbydRVj98hQZvR2cf4t8WtcoUVjAuJykxxuqauiJpJqwB7m"
            new = "5Gj9WtHRjdLFrG7bP46rUtdW3K64PkHy8CWzoAAniHrr4zr6"
            height = 9629304
            substrate = _FakeSubstrate(
                owners=[(_Value(70), _Value(old))],
                blocks={height: [_announce_extrinsic(old, new)]},
            )
            event = {
                "event_id": "announce-with-target", "netuid": 70,
                "block_hash": "0x" + "a" * 64, "block_number": height,
                "raw_data": {"value": {"extrinsic_idx": 0}},
                "details": {
                    "rule_id": "coldkey_swap_announced",
                    "fields": {"who": old,
                               "new_coldkey_hash": "0xebe7a230c7f11010686d2981c2ab0840eea719dc06afcbe2191f7d239032b259"},
                    "execution_block": 9665304,
                },
            }
            enriched = collector.enrich_coldkey_swap_announcement(
                dict(event), event["block_hash"], substrate,
            )
            summary = enriched["summary"]
            self.assertIn(f"旧冷钥 {mask_address(old)} → 目标冷钥 {mask_address(new)}", summary)
            self.assertIn("SN70", summary)
            self.assertIn("预计执行区块 9665304", summary)
            self.assertNotIn(new, summary)
            self.assertNotIn(old, summary)
            self.assertEqual(enriched["details"]["coldkey_swap_announcement"]["new_coldkey"], new)

    def test_extrinsic_helper_skips_other_signers_and_calls(self) -> None:
        old = "5GbydRVj98hQZvR2cf4t8WtcoUVjAuJykxxuqauiJpJqwB7m"
        new = "5Gj9WtHRjdLFrG7bP46rUtdW3K64PkHy8CWzoAAniHrr4zr6"
        other = _announce_extrinsic("5OTHER", "5WRONG")
        valid = _announce_extrinsic(old, new)
        substrate = _FakeSubstrate(blocks={100: [other, valid]})
        self.assertEqual(
            announced_coldkey_from_block(substrate, 100, actor=old), new,
        )
        self.assertEqual(announced_coldkey_from_block(substrate, 999, actor=old), "")

    def test_repair_updates_existing_hash_only_announcement(self) -> None:
        """历史消息一并修复：只改事件详情与摘要，不新增事件历史。"""
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector = self._collector(store)
            old = "5GbydRVj98hQZvR2cf4t8WtcoUVjAuJykxxuqauiJpJqwB7m"
            new = "5Gj9WtHRjdLFrG7bP46rUtdW3K64PkHy8CWzoAAniHrr4zr6"
            height = 9629304
            raw = {
                "raw_id": "finney:block:repair", "event_index": 1,
                "module": "SubtensorModule", "event_name": "ColdkeySwapAnnounced",
                "raw": {
                    "height": height, "block_hash": "0x" + "b" * 64,
                    "module": "SubtensorModule", "event_name": "ColdkeySwapAnnounced",
                    "attributes": {"who": old, "new_coldkey_hash": "0xabc"},
                    "value": {"extrinsic_idx": 0},
                },
            }
            event = collector._event_record(
                raw, "0x" + "b" * 64, height, 497,
                "2026-12-01T20:08:39.746Z",
            )
            _, created = store.create_event(event)
            self.assertTrue(created)
            before = store.list_events({"event_name": "ColdkeySwapAnnounced"})
            self.assertEqual(len(before), 1)
            self.assertNotIn('"new_coldkey"', json.dumps(before[0]["details"]))

            substrate = _FakeSubstrate(
                owners=[(_Value(70), _Value(old))],
                blocks={height: [_announce_extrinsic(old, new)]},
            )
            collector._worker_substrate = lambda: substrate
            self.assertEqual(collector.repair_announced_swap_targets(), 1)

            after = store.list_events({"event_name": "ColdkeySwapAnnounced"})
            self.assertEqual(len(after), 1)
            self.assertEqual(after[0]["event_id"], before[0]["event_id"])
            self.assertIn(f"目标冷钥 {mask_address(new)}", after[0]["summary"])
            self.assertEqual(
                after[0]["details"]["coldkey_swap_announcement"]["new_coldkey"], new,
            )

    def test_repair_preserves_existing_netuid_when_lookup_fails(self) -> None:
        """修复目标地址时不能让已定位的 SN 编号退化成“待核实”。"""
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector = self._collector(store)
            old = "5GbydRVj98hQZvR2cf4t8WtcoUVjAuJykxxuqauiJpJqwB7m"
            new = "5Gj9WtHRjdLFrG7bP46rUtdW3K64PkHy8CWzoAAniHrr4zr6"
            height = 9629304
            event = {
                "event_id": "repair-keep-netuid", "network": "finney",
                "source": "chain", "source_url": "", "event_type": "冷键交换",
                "event_name": "SubtensorModule.ColdkeySwapAnnounced",
                "event_at": "2026-12-01T20:08:39.746Z",
                "summary": "SN70 项目方冷键交换已发起：旧冷钥 5Gby…wB7m，目标冷钥哈希 0xe…",
                "details": {
                    "rule_id": "coldkey_swap_announced",
                    "fields": {"who": old, "new_coldkey_hash": "0xabc"},
                    "affected_subnets": [70],
                },
                "raw_data": {"value": {"extrinsic_idx": 0}},
                "block_number": height, "block_hash": "0x" + "b" * 64,
                "event_index": 0, "chain_status": "observed",
                "enrichment_status": "complete", "confidence": "high",
                "netuid": 70,
            }
            store.process_chain_block(
                "finney", height, "0x" + "b" * 64, "0x0", 497, [], [event],
            )
            substrate = _FakeSubstrate(blocks={height: [_announce_extrinsic(old, new)]})
            collector._worker_substrate = lambda: substrate
            self.assertEqual(collector.repair_announced_swap_targets(), 1)
            after = store.list_events({"event_name": "ColdkeySwapAnnounced"})[0]
            self.assertEqual(after["netuid"], 70)
            self.assertIn("SN70", after["summary"])
            self.assertNotIn("SN待核实", after["summary"])
            self.assertIn(f"目标冷钥 {mask_address(new)}", after["summary"])

    def test_repair_backfilled_event_uses_announcement_block(self) -> None:
        """回填事件的 block_number 是执行块，修复时必须回退 5 天再读公告 extrinsic。"""
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector = self._collector(store)
            old = "5GbydRVj98hQZvR2cf4t8WtcoUVjAuJykxxuqauiJpJqwB7m"
            new = "5Gj9WtHRjdLFrG7bP46rUtdW3K64PkHy8CWzoAAniHrr4zr6"
            announce_height = 9629304
            exec_height = announce_height + COLDKEY_SWAP_ANNOUNCE_LEAD_BLOCKS
            event = {
                "event_id": "backfilled-1", "network": "finney", "source": "chain",
                "source_url": "", "event_type": "冷键交换",
                "event_name": "SubtensorModule.ColdkeySwapAnnounced",
                "event_at": "2026-12-01T20:08:39.746Z",
                "summary": f"SN70 项目方冷键交换已发起：{mask_address(old)}，"
                           f"目标冷钥哈希 0xeb…，预计执行区块 {exec_height}",
                "details": {
                    "rule_id": "coldkey_swap_announced",
                    "fields": {"who": old, "new_coldkey_hash": "0xabc"},
                    "execution_block": exec_height,
                    "backfilled": True,
                },
                "raw_data": {},
                "block_number": exec_height, "block_hash": "",
                "event_index": 0, "chain_status": "observed",
                "enrichment_status": "complete", "confidence": "high",
                "netuid": 70,
            }
            store.process_chain_block(
                "finney", exec_height, "", "", None, [], [event],
            )
            substrate = _FakeSubstrate(
                owners=[(_Value(70), _Value(old))],
                blocks={announce_height: [_announce_extrinsic(old, new)]},
            )
            collector._worker_substrate = lambda: substrate
            self.assertEqual(collector.repair_announced_swap_targets(), 1)
            after = store.list_events({"event_name": "ColdkeySwapAnnounced"})
            self.assertIn(f"目标冷钥 {mask_address(new)}", after[0]["summary"])
            self.assertIn(f"预计执行区块 {exec_height}", after[0]["summary"])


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
