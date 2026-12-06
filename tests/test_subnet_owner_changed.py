"""治理权易主（SubnetOwnerChanged）监控回归测试（1.0.41）。

事实依据（RaoFoundation/subtensor v448 lock.rs 的 change_subnet_owner_if_needed）：
满足子网年龄 ≥ 1 年、领先 hotkey 单独 > 18% eligible alpha、且能解析到真实
coldkey 后，链在每个 epoch 自动改写 SubnetOwner / SubnetOwnerHotkey，并发出
``SubnetOwnerChanged { netuid, old_coldkey, new_coldkey }``。这是「治理权挑战成功」
的权威信号——不是冷键交换（后者是独立的恢复机制，且目标冷键有活跃锁仓时会失败）。

测试锁定三件事：
1. 真事件摘要带 SNx + 新旧 owner 掩码，完整地址绝不出现在摘要里。
2. 字段缺失时不编造地址，明确标注待核实。
3. 模拟信号能渲染用户传进来的地址掩码，且登记在信号目录里。
"""

from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OLD_OWNER = "5HK5714mR9pWoCqjNNGGrgxVfPwzZQp3dQmN8sTf7YcLdApo"
NEW_OWNER = "5F3sa2TJAWMqDhXG6jhV4N8ko9Rk7sZCwE2bYpLmNqV6tRdx"
NETUID = 93


def _config() -> dict:
    return json.loads(
        (ROOT / "app/event_monitor/config/event_rules.json").read_text(encoding="utf-8")
    )


def _chain_event_record(attributes: dict) -> dict:
    """走真实 _event_record 分支，避免测试自己复刻摘要逻辑。"""
    from app.event_monitor.chain import ChainCollector
    from app.event_monitor.rules import load_rules

    rules, _ = load_rules(ROOT / "app/event_monitor/config/event_rules.json")
    collector = object.__new__(ChainCollector)
    collector.rules = rules
    collector.network = "finney"
    raw = {
        "raw_id": f"finney:0xabc:{NETUID}",
        "event_index": NETUID,
        "module": "SubtensorModule",
        "event_name": "SubnetOwnerChanged",
        "raw": {
            "height": 9659415,
            "block_hash": "0xabc",
            "module": "SubtensorModule",
            "event_name": "SubnetOwnerChanged",
            "attributes": attributes,
            "value": {},
            "phase": None,
            "extrinsic_idx": None,
        },
    }
    record = collector._event_record(raw, "0xabc", 9659415, 498, "2026-12-06T00:00:00Z")
    assert record is not None
    return record


# -- 真事件 ------------------------------------------------------------------

def test_rule_is_registered_and_not_enriched():
    rule = [r for r in _config()["rules"] if r.get("id") == "subnet_owner_changed"]
    assert len(rule) == 1
    # 事件自带 netuid，不需要像冷键交换那样走链上反查兜底。
    assert rule[0]["netuid_index"] == 0
    assert rule[0]["field_indices"] == {
        "netuid": 0, "old_coldkey": 1, "new_coldkey": 2,
    }
    assert rule[0]["enrichment"] == "none"


def test_summary_masks_both_owners_and_keeps_netuid():
    from app.event_monitor.address_monitor import mask_address

    record = _chain_event_record({
        "netuid": NETUID,
        "old_coldkey": OLD_OWNER,
        "new_coldkey": NEW_OWNER,
    })
    assert record["netuid"] == NETUID
    summary = record["summary"]
    assert f"SN{NETUID}" in summary
    assert "治理权易主" in summary
    assert mask_address(OLD_OWNER) in summary
    assert mask_address(NEW_OWNER) in summary
    # 规则：完整地址不得出现在摘要里，只能由复制按钮提供。
    assert OLD_OWNER not in summary
    assert NEW_OWNER not in summary
    assert record["enrichment_status"] == "complete"


def test_summary_without_owner_fields_says_pending():
    """字段解不出时不能编造地址，也不能退化成旧的「已变更」。"""
    record = _chain_event_record({"netuid": NETUID})
    assert "地址待核实" in record["summary"]
    assert OLD_OWNER not in record["summary"]


# -- 模拟信号 -----------------------------------------------------------------

def test_simulation_signal_is_registered():
    signals = {s["id"]: s for s in _config()["simulation_signals"]}
    signal = signals["subnet_owner_changed"]
    assert signal["event_name"] == "SubtensorModule.SubnetOwnerChanged"
    assert "{old_owner}" in signal["summary"]
    assert "{new_owner}" in signal["completed_summary"]


def test_signal_summary_renders_masked_owners():
    from app.event_monitor.address_monitor import mask_address
    from app.event_monitor.server import _signal_summary

    template = "SN{netuid} 子网治理权易主：旧 owner {old_owner} → 新 owner {new_owner}"
    summary = _signal_summary(template, NETUID, {
        "old_coldkey": OLD_OWNER, "new_coldkey": NEW_OWNER,
    })
    assert f"SN{NETUID}" in summary
    assert mask_address(OLD_OWNER) in summary
    assert mask_address(NEW_OWNER) in summary
    assert OLD_OWNER not in summary
    assert NEW_OWNER not in summary


def test_signal_summary_without_addresses_says_pending():
    from app.event_monitor.server import _signal_summary

    template = "SN{netuid} 子网治理权易主：旧 owner {old_owner} → 新 owner {new_owner}"
    summary = _signal_summary(template, NETUID, {})
    assert "地址待核实" in summary


def test_other_signal_templates_unchanged():
    """新增可选 details 参数不能把旧模板的 {netuid} 渲染弄坏。"""
    from app.event_monitor.server import _signal_summary

    assert _signal_summary("SN{netuid} 已注册", 82) == "SN82 已注册"
