from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import struct
import time
import threading
import urllib.request
from urllib.parse import urlparse, urlunparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

import xxhash

from .address_monitor import (
    address_event_record,
    append_project_owner_suffix,
    derived_stake_transfer_buy_raw,
    mask_address,
    project_owner_tags_for_raw_event,
)
from .github import parse_github_repository
from .rules import event_fields, get_rule
from .storage import Store, now_iso
from .substrate_adapter import AsyncSubstrateAdapter
from ..rpc_failover import open_direct
from ..shared_chain import SharedChainResetError

LOG = logging.getLogger(__name__)
EVENT_PARSER_STATE = "chain:dict-event-parser:v2"
EVENT_PARSER_BACKFILL_BLOCKS = max(0, int(os.getenv("WALLET_LINK_EVENT_BACKFILL_BLOCKS", "200")))
# 冷键交换生命周期里以“发起方冷键”（who / coldkey）为主体的事件，
# 统一按发起方冷键反查 SubnetOwner 定位子网编号。
COLDKEY_SWAP_ANNOUNCE_RULE_IDS = frozenset({
    "coldkey_swap_announced", "coldkey_swap_reset",
    "coldkey_swap_disputed", "coldkey_swap_cleared",
})
COLDKEY_SWAP_STORAGE = "ColdkeySwapAnnouncements"
# 事件与存储只登记 new_coldkey_hash；明文目标冷钥在同区块的 extrinsic 调用参数里。
# 必须读 extrinsic 才能像其他链上浏览器一样显示目标冷钥地址。
COLDKEY_SWAP_ANNOUNCE_FUNCTIONS = frozenset({
    "announce_coldkey_swap_v2", "announce_coldkey_swap", "schedule_swap_coldkey",
})
# 安全等待期约 5 天（12 秒/块 → 36000 块），用于历史回填时反推公告区块。
COLDKEY_SWAP_ANNOUNCE_LEAD_BLOCKS = 36000
COLDKEY_TARGET_REPAIR_STATE = "chain:coldkey-target-repair:v1"
# 身份事件在部分 runtime 下事件属性无法解出 netuid，补全省略时的明确状态说明。
IDENTITY_NETUID_UNRESOLVED = "SN待核实"
LIFECYCLE_BACKFILL_STATE = "chain:lifecycle-backfill:v1"
LIFECYCLE_BACKFILL_VERSION = 1
# SubtensorModule.SubnetEmissionWeights 是固定五槽 u64 向量：
# [burn, recycle, owner, validator, miner]，u64::MAX 表示 100%。
EMISSION_WEIGHT_ONE = (1 << 64) - 1
EMISSION_WEIGHT_SLOTS = ("burn", "recycle", "owner", "validator", "miner")
EMISSION_SPLIT_LABELS = ((2, "owner"), (3, "validators"), (4, "miners"))
# 五槽权重任一变化小于 0.01 个百分点时视为链上舍入噪声，不推送（1.0.35）。
EMISSION_NOISE_THRESHOLD_PERCENT = 0.01
# 做空机制上线：全网治理开关，官方尚未定稿，多候选名兜底探测（1.0.35）。
# 旧候选来自 PR #3268；1.0.42 起追加 PR #3379 的正式开关
# ``Lending.IsShortingEnabled``（pallet 名带点号时在 _scan_shorts_enabled_http
# 里拆成 pallet/storage，不能只按 SubtensorModule 前缀去读）。
SHORTS_ENABLED_STORAGE_CANDIDATES = (
    "ShortsEnabled",
    "ShortingEnabled",
    "ShortEnabled",
    "Lending.IsShortingEnabled",
)
SHORTS_ENABLED_CURSOR = "chain:shorts-enabled:v1"
SHORTS_ENABLED_EVENT_NAME = "SubtensorModule.ShortsEnabled"
# 主网区块活性重点监控（1.0.49）：因安全问题主网停块时，先推「全网 主网区块停止出块」
# 告警确认监控生效，一旦 best_height 重新增长立即推「全网 主网区块已恢复出块」重点事件。
# 判定基于 chain_getHeader 的 best_height 与上次前进时刻，阈值远大于正常 12 秒出块间隔，
# 避免 RPC 抖动误报；首次观察只建基线，停块/恢复各自在一个周期内幂等推送一次。
MAINNET_BLOCK_CURSOR = "chain:mainnet-block-liveness:v1"
MAINNET_BLOCK_SETTINGS_CURSOR = "watch:mainnet-block-monitor"
MAINNET_BLOCK_STALL_SECONDS = 90
MAINNET_BLOCK_HALT_EVENT_NAME = "Chain.MainnetBlockHalted"
MAINNET_BLOCK_RESUME_EVENT_NAME = "Chain.MainnetBlockResumed"
MAINNET_BLOCK_EVENT_TYPE = "主网区块"
# 主网 RPC 节点自动切换（1.0.50）：全网级重点事件，与停块/恢复事件同规格。
RPC_SWITCH_EVENT_NAME = "Chain.RpcEndpointSwitched"
RPC_SWITCH_EVENT_TYPE = "RPC节点"


def _decode_emission_weights(value: str | None) -> list[int] | None:
    """解码 SubnetEmissionWeights 的 SCALE 编码值，失败返回 None。"""
    if not value:
        return None
    try:
        raw = bytes.fromhex(str(value).removeprefix("0x"))
        length, offset = _decode_compact(raw, 0)
    except (TypeError, ValueError, IndexError):
        return None
    if length < len(EMISSION_WEIGHT_SLOTS) or offset + length * 8 > len(raw):
        return None
    try:
        return [int(item) for item in struct.unpack_from(f"<{length}Q", raw, offset)]
    except struct.error:
        return None


def _emission_weight_percent(weight: int) -> int:
    """整数百分比，仅用于详情展示与兼容旧断言；摘要不得直接用它抹平小数变化。"""
    return round(int(weight) / EMISSION_WEIGHT_ONE * 100)


def _emission_weight_percent_exact(weight: int) -> float:
    """未取整的百分比，用于自适应摘要和噪声阈值判定。"""
    return int(weight) / EMISSION_WEIGHT_ONE * 100


def _emission_slot_changed(previous: int, current: int) -> bool:
    """单槽变化是否达到噪声阈值（百分点），过滤 rao 级微抖动。"""
    return abs(_emission_weight_percent_exact(current) - _emission_weight_percent_exact(previous)) >= EMISSION_NOISE_THRESHOLD_PERCENT


def _emission_weights_changed(previous: list[int], current: list[int]) -> bool:
    """五槽中任一槽变化达到阈值即视为真实变更。"""
    return any(
        _emission_slot_changed(old, new)
        for old, new in zip(previous, current)
    )


def _format_emission_slot(previous: int, current: int) -> str | None:
    """自适应精度格式化单个槽位：整数不同显示整数，整数相同但小数不同显示两位。"""
    if not _emission_slot_changed(previous, current):
        return None
    old_int = _emission_weight_percent(previous)
    new_int = _emission_weight_percent(current)
    if old_int != new_int:
        return f"{old_int}% → {new_int}%"
    return (
        f"{_emission_weight_percent_exact(previous):.2f}% → "
        f"{_emission_weight_percent_exact(current):.2f}%"
    )


def _emission_split_summary(netuid: int, previous: list[int], current: list[int]) -> str:
    """生成 Emission split changed 摘要：SN 编号最前，只列变化槽位，精度自适应。"""
    parts: list[str] = []
    for index, label in EMISSION_SPLIT_LABELS:
        # 数组可能只有 3 槽或长度不一致，越界视为无变化。
        if index >= len(previous) or index >= len(current):
            continue
        change = _format_emission_slot(previous[index], current[index])
        if change:
            parts.append(f"{label} {change}")
    for index, label in ((0, "burn"), (1, "recycle")):
        if index >= len(previous) or index >= len(current):
            continue
        change = _format_emission_slot(previous[index], current[index])
        if change:
            parts.append(f"{label} {change}")
    return f"SN{netuid} Emission split changed：" + (" · ".join(parts) if parts else "无实质变化")


def _json_value(value: Any) -> Any:
    if hasattr(value, "value"):
        raw = value.value
        return _json_value(raw() if callable(raw) else raw)
    if isinstance(value, dict):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(v) for v in value]
    if isinstance(value, bytes):
        return "0x" + value.hex()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "serialize"):
        try:
            return _json_value(value.serialize())
        except Exception:
            pass
    return str(value)


def _result(response: Any) -> Any:
    if isinstance(response, dict) and "result" in response:
        return response["result"]
    return response


def _extrinsic_call(extrinsic: Any) -> dict[str, Any]:
    """兼容 GenericExtrinsic / 普通 dict / RPC result 包裹三种形态。"""
    value = _result(extrinsic)
    if not isinstance(value, dict):
        value = getattr(value, "value", None)
    if not isinstance(value, dict):
        return {}
    call = value.get("call")
    return call if isinstance(call, dict) else value


def announced_coldkey_from_block(
    substrate: Any,
    block_number: int | None,
    *,
    actor: str = "",
    extrinsic_index: int | None = None,
) -> str:
    """从公告区块的 extrinsic 参数取明文新冷钥；事件本身只有哈希。

    Bittensor 的 `ColdkeySwapAnnounced` 事件只带 `new_coldkey_hash`，但同一区块中
    签名调用 `announce_coldkey_swap_v2` 的 `new_coldkey` 参数是明文 AccountId，
    链上浏览器展示的目标地址就来自这里。取不到时返回空串，由调用方回退到哈希。
    """
    if not block_number:
        return ""
    try:
        block = substrate.get_block(int(block_number))
    except Exception as exc:
        LOG.warning("Cannot read announcement block %s: %s", block_number, exc)
        return ""
    extrinsics = (block or {}).get("extrinsics") or []
    ordered = extrinsics
    if extrinsic_index is not None and 0 <= int(extrinsic_index) < len(extrinsics):
        ordered = [extrinsics[int(extrinsic_index)], *extrinsics]
    for extrinsic in ordered:
        call = _extrinsic_call(extrinsic)
        if str(call.get("call_module") or "") != "SubtensorModule":
            continue
        if str(call.get("call_function") or "") not in COLDKEY_SWAP_ANNOUNCE_FUNCTIONS:
            continue
        raw_value = getattr(extrinsic, "value", None)
        signer = str(raw_value.get("address") or "") if isinstance(raw_value, dict) else ""
        if actor and signer and not _account_equal(signer, actor):
            continue
        for arg in call.get("call_args") or []:
            if not isinstance(arg, dict) or str(arg.get("name") or "") != "new_coldkey":
                continue
            candidate = _json_value(arg.get("value"))
            if isinstance(candidate, str) and candidate.startswith("5"):
                return candidate
    return ""


def _height(header: dict[str, Any]) -> int:
    return int(str(header["number"]), 16)


def _attributes(event: Any) -> dict[str, Any]:
    if isinstance(event, dict):
        candidate = event.get("attributes")
        if not isinstance(candidate, (dict, list, tuple)):
            nested = event.get("event")
            candidate = nested.get("attributes") if isinstance(nested, dict) else None
        params = candidate
    else:
        params = getattr(event, "params", None)
        if not isinstance(params, (dict, list, tuple)):
            value = getattr(event, "value", {})
            if callable(value):
                value = value()
            if isinstance(value, dict):
                candidate = value.get("attributes", value.get("params"))
                if isinstance(candidate, (dict, list, tuple)):
                    params = candidate
                elif candidate is not None:
                    params = [candidate]
                else:
                    params = []
            elif params is None:
                params = []
            else:
                params = [params]
    if not isinstance(params, (dict, list, tuple)):
        params = []
    if isinstance(params, dict):
        return {str(k): _json_value(v) for k, v in params.items()}
    result: dict[str, Any] = {}
    for index, item in enumerate(params or []):
        if isinstance(item, dict):
            name = item.get("name") or item.get("type")
            val = item.get("value")
            if name:
                result[str(name)] = _json_value(val)
            else:
                result[str(index)] = _json_value(item)
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            result[str(item[0])] = _json_value(item[1])
        else:
            result[str(index)] = _json_value(item)
    return result


def _number(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value, 0) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return None


def _with_subnet_prefix(summary: Any, netuid: Any = None) -> str:
    text = str(summary or "").strip()
    if re.match(r"^SN(?:\d|待定|未定位|不适用)", text):
        return text
    number = _number(netuid)
    prefix = f"SN{number}" if number is not None else "SN待定"
    return f"{prefix} {text}".strip()


def _timestamp(value: Any) -> str:
    try:
        millis = int(value)
        return datetime.fromtimestamp(millis / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (TypeError, ValueError, OSError, OverflowError):
        return now_iso()


def _parse_iso_epoch(value: Any) -> float | None:
    """把 now_iso() 生成的 UTC ISO 时间解析成 epoch 秒，失败返回 None。"""
    if not value:
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return None


def _format_halt_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} 秒"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} 分 {rest} 秒" if rest else f"{minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分" if minutes else f"{hours} 小时"


def _mainnet_block_liveness_event(
    *, network: str, kind: str, height: int, detected_at: str,
    stall_started_at: str | None, idle_seconds: float | None,
) -> dict[str, Any]:
    """构造全网级主网区块停块/恢复事件（遵守规则 40：netuid=0、摘要以「全网」开头）。"""
    resumed = kind == "resumed"
    event_name = MAINNET_BLOCK_RESUME_EVENT_NAME if resumed else MAINNET_BLOCK_HALT_EVENT_NAME
    event_id = hashlib.sha256(
        f"{network}:mainnet-block-liveness:{kind}:{height}:{stall_started_at or ''}".encode()
    ).hexdigest()
    if resumed:
        summary = (
            f"全网 主网区块已恢复出块（新高度 {height}，"
            f"此前停块约 {_format_halt_duration(idle_seconds or 0)}；"
            "协议级变更，无单一子网编号）"
        )
    else:
        summary = (
            f"全网 主网区块停止出块（已超过 {MAINNET_BLOCK_STALL_SECONDS} 秒无新块，"
            f"停在高度 {height}；协议级变更，无单一子网编号）"
        )
    return {
        "event_id": event_id,
        "network": network,
        "netuid": 0,
        "event_type": MAINNET_BLOCK_EVENT_TYPE,
        "event_name": event_name,
        "source": "chain",
        "source_url": "https://polkadot.js.org/apps/"
                      "?rpc=wss%3A%2F%2Fentrypoint-finney.opentensor.ai%3A443"
                      f"#/explorer/query/{height}",
        "event_at": detected_at,
        "summary": summary,
        "details": {
            "field": "chain_getHeader.number",
            "kind": kind,
            "height": height,
            "stall_started_at": stall_started_at,
            "idle_seconds": round(idle_seconds, 1) if idle_seconds is not None else None,
            "stall_threshold_seconds": MAINNET_BLOCK_STALL_SECONDS,
            "detection_method": "head_liveness",
            "network_wide": True,
            "priority_level": 2,
        },
        "raw_data": {
            "kind": kind,
            "height": height,
            "stall_started_at": stall_started_at,
        },
        "block_number": height,
        "block_hash": None,
        "event_index": None,
        "chain_status": "observed",
        "enrichment_status": "complete",
        "confidence": "high",
    }


def rpc_switch_event(
    decision: dict[str, Any],
    *,
    network: str,
    detected_at: str | None = None,
) -> dict[str, Any]:
    """构造全网级 RPC 节点切换重点事件（遵守规则 40：netuid=0、摘要以「全网」开头）。"""

    from_url = str(decision.get("from") or "")
    to_url = str(decision.get("to") or "")
    from_label = str(decision.get("from_label") or from_url or "待核实")
    to_label = str(decision.get("to_label") or to_url or "待核实")
    reason = str(decision.get("reason") or "主网连接异常").strip()[:160]
    mode = "手动切换" if decision.get("manual") else "自动切换"
    detected_at = detected_at or now_iso()
    event_id = hashlib.sha256(
        f"{network}:rpc-endpoint-switched:{from_url}:{to_url}:{time.time_ns()}".encode()
    ).hexdigest()
    summary = (
        f"全网 RPC 节点已切换：{from_label} → {to_label}"
        f"（{mode}，原因：{reason}；协议级变更，无单一子网编号）"
    )
    return {
        "event_id": event_id,
        "network": network,
        "netuid": 0,
        "event_type": RPC_SWITCH_EVENT_TYPE,
        "event_name": RPC_SWITCH_EVENT_NAME,
        "source": "chain",
        "source_url": to_url,
        "event_at": detected_at,
        "summary": summary,
        "details": {
            "from_url": from_url,
            "to_url": to_url,
            "from_label": from_label,
            "to_label": to_label,
            "mode": mode,
            "reason": reason,
            "height": decision.get("height"),
            "detection_method": "rpc_failover",
            "network_wide": True,
            "priority_level": 2,
        },
        "raw_data": {
            "from": from_url,
            "to": to_url,
            "reason": reason,
            "manual": bool(decision.get("manual")),
        },
        "block_number": None,
        "block_hash": None,
        "event_index": None,
        "chain_status": "observed",
        "enrichment_status": "complete",
        "confidence": "high",
    }


def _mainnet_block_liveness_step(
    cursor: dict[str, Any] | None,
    best_height: int,
    now_ts: float,
    detected_at: str,
    *,
    network: str,
    enabled: bool = True,
    stall_seconds: int = MAINNET_BLOCK_STALL_SECONDS,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """主网区块活性状态机（纯函数，便于单测）。

    状态字段：
      - last_height：上次观察到的最高区块高度
      - last_advance_at：last_height 最后一次前进的 ISO 时间（跨重启可比较）
      - halted：当前是否已推送过停块告警且尚未恢复
      - stall_started_at：本次停块的起点时间（用于恢复摘要与事件幂等）

    约定：
      - 首次观察只建基线，不推送；开关关闭只更新基线、不推送。
      - 高度前进：若此前 halted，推一条「恢复出块」重点事件并清除 halted；
        否则仅推进基线。
      - 高度不变且超过阈值：若未 halted，推一条「停止出块」告警并置 halted；
        已 halted 则幂等不重复推。
      - 高度回退（重组）：只更新基线，不误判停块/恢复。
    """
    base = {
        "enabled": enabled,
        "last_height": best_height,
        "last_advance_at": detected_at,
        "halted": False,
        "stall_started_at": None,
    }
    if cursor is None or not enabled or cursor.get("enabled") != enabled:
        return base, None
    last_height = int(cursor.get("last_height") or 0)
    last_advance_at = cursor.get("last_advance_at")
    last_advance_ts = _parse_iso_epoch(last_advance_at)
    halted = bool(cursor.get("halted"))
    stall_started_at = cursor.get("stall_started_at")

    if best_height > last_height:
        idle_seconds = None
        if last_advance_ts is not None:
            idle_seconds = max(0.0, now_ts - last_advance_ts)
        event = None
        if halted:
            event = _mainnet_block_liveness_event(
                network=network, kind="resumed", height=best_height,
                detected_at=detected_at, stall_started_at=stall_started_at,
                idle_seconds=idle_seconds,
            )
        return {
            "enabled": enabled,
            "last_height": best_height,
            "last_advance_at": detected_at,
            "halted": False,
            "stall_started_at": None,
        }, event

    if best_height < last_height:
        # 链回退/重组，仅同步基线，避免误报停块。
        return base, None

    # 高度不变：判断是否达到停块阈值。
    if halted:
        return cursor, None
    if last_advance_ts is None:
        return {**cursor, "last_advance_at": detected_at}, None
    idle_seconds = max(0.0, now_ts - last_advance_ts)
    if idle_seconds < stall_seconds:
        return cursor, None
    event = _mainnet_block_liveness_event(
        network=network, kind="halted", height=best_height,
        detected_at=detected_at, stall_started_at=last_advance_at,
        idle_seconds=idle_seconds,
    )
    return {
        "enabled": enabled,
        "last_height": best_height,
        "last_advance_at": last_advance_at,
        "halted": True,
        "stall_started_at": last_advance_at,
    }, event


class ChainCollector:
    def __init__(self, *, url: str, network: str, store: Store,
                 rules: dict[tuple[str, str], dict[str, Any]], publish: Any,
                 status: Any, poll_seconds: float = 2.0, max_blocks_per_poll: int = 100,
                 fetch_workers: int = 3, profile_sync_seconds: int = 604800,
                 subnet_lifecycle_callback: Any = None):
        self.url = url
        self.network = network
        self.store = store
        self.rules = rules
        self.publish = publish
        self.status = status
        self.poll_seconds = poll_seconds
        self.profile_sync_seconds = max(300, profile_sync_seconds)
        self.max_blocks_per_poll = max_blocks_per_poll
        self.subnet_lifecycle_callback = subnet_lifecycle_callback
        self.substrate: Any = None
        self._connection_generation = 0
        self.last_spec_version: int | None = None
        self.last_repository_sync: float = 0.0
        self.last_profile_sync_at: str | None = None
        self.last_trading_sync: float = 0.0
        self._repository_sync_lock = threading.Lock()
        self._repository_sync_thread: threading.Thread | None = None
        self._trading_sync_lock = threading.Lock()
        self._trading_sync_thread: threading.Thread | None = None
        self._worker_local = threading.local()
        self._metadata_lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, fetch_workers),
            thread_name_prefix=f"chain-fetch-{network}",
        )
        self._enrichment_executor = ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix=f"chain-enrich-{network}",
        )

    def connect(self) -> None:
        self.substrate = self._new_substrate()
        self._connection_generation += 1
        self.status("chain", "connected", {"network": self.network, "endpoint": self.url})

    def set_url(self, url: str) -> None:
        """RPC 切换后让事件采集与 HTTP RPC 辅助函数跟随当前节点。"""

        self.url = url
        self.force_reconnect()

    def force_reconnect(self) -> dict[str, Any]:
        """Drop this collector's adapter handle so the run loop reconnects."""

        previous = self.substrate
        self.substrate = None
        self._connection_generation += 1
        try:
            if previous is not None:
                previous.close()
        except Exception:
            pass
        stamp = now_iso()
        self.status("chain", "connecting", {
            "network": self.network,
            "endpoint": self.url,
            "manual_reset": True,
            "updated_at": stamp,
        })
        return {
            "state": "connecting",
            "connection_generation": self._connection_generation,
            "updated_at": stamp,
        }

    def rpc(self, method: str, params: list[Any] | None = None) -> Any:
        if self.substrate is None:
            raise RuntimeError("chain connection is not initialized")
        return _result(self.substrate.rpc_request(method, params or []))

    def _new_substrate(self) -> Any:
        return AsyncSubstrateAdapter(self.url)

    def hash_at(self, height: int) -> str:
        result = self.rpc("chain_getBlockHash", [height])
        if not result:
            raise RuntimeError(f"RPC returned no block hash for height {height}")
        return str(result)

    def version_at(self, block_hash: str) -> int | None:
        try:
            value = self.rpc("state_getRuntimeVersion", [block_hash])
            return int(value["specVersion"]) if value else None
        except Exception:
            LOG.exception("Could not read runtime version at %s", block_hash)
            return None

    def _capture_runtime_metadata(self, substrate: Any, block_hash: str,
                                  spec_version: int | None) -> None:
        if spec_version is None or self.store.has_runtime_metadata(self.network, spec_version):
            return
        with self._metadata_lock:
            if self.store.has_runtime_metadata(self.network, spec_version):
                return
            metadata = _result(substrate.rpc_request("state_getMetadata", [block_hash]))
            metadata_hex = metadata if isinstance(metadata, str) else json.dumps(
                _json_value(metadata), ensure_ascii=False, separators=(",", ":")
            )
            digest = hashlib.sha256(metadata_hex.encode("utf-8")).hexdigest()
            self.store.save_runtime_metadata(
                self.network, spec_version, block_hash, digest, metadata_hex
            )

    def _event_name(self, event: Any, name: str) -> str:
        aliases = {
            "event_module": ("event_module", "module_id", "moduleId"),
            "event": ("event_id", "eventId", "event"),
        }.get(name, (name, name.replace("_", "")))
        payload = event if isinstance(event, dict) else getattr(event, "value", {})
        if callable(payload):
            payload = payload()
        candidates: list[dict[str, Any]] = []
        if isinstance(payload, dict):
            candidates.append(payload)
            nested = payload.get("event")
            if isinstance(nested, dict):
                candidates.append(nested)
        for candidate in candidates:
            for alias in aliases:
                part = candidate.get(alias)
                if part is None or part is candidate or isinstance(part, dict):
                    continue
                return str(getattr(part, "name", part))
        if not isinstance(event, dict):
            part = getattr(event, name, None)
            if part is not None and not isinstance(part, dict):
                return str(getattr(part, "name", part))
        return "unknown"

    def _event_index(self, event: Any, fallback: int) -> int:
        value = event.get("event_index") if isinstance(event, dict) else getattr(event, "event_index", None)
        if value is None:
            raw_value = event if isinstance(event, dict) else getattr(event, "value", {})
            if callable(raw_value):
                raw_value = raw_value()
            if isinstance(raw_value, dict):
                value = raw_value.get("event_index")
        value = fallback if value is None else value
        try:
            return int(str(value), 0) if isinstance(value, str) else int(value)
        except (ValueError, TypeError):
            return fallback

    def _raw_record(self, event: Any, block_hash: str, height: int, event_index: int) -> dict[str, Any]:
        module = self._event_name(event, "event_module")
        name = self._event_name(event, "event")
        value = event if isinstance(event, dict) else getattr(event, "value", {})
        if callable(value):
            value = value()
        return {
            "raw_id": f"{self.network}:{block_hash}:{event_index}",
            "event_index": event_index,
            "module": module,
            "event_name": name,
            "raw": {"height": height, "block_hash": block_hash, "module": module,
                    "event_name": name, "attributes": _attributes(event), "value": _json_value(value),
                    "phase": _json_value(
                        getattr(event, "phase", None)
                        or (value.get("phase") if isinstance(value, dict) else None)
                    ),
                    "extrinsic_idx": _json_value(
                        getattr(event, "extrinsic_idx", None)
                        if getattr(event, "extrinsic_idx", None) is not None
                        else (value.get("extrinsic_idx") if isinstance(value, dict) else None)
                    )},
        }

    def _event_record(self, raw: dict[str, Any], block_hash: str, height: int, spec_version: int | None,
                      event_at: str) -> dict[str, Any] | None:
        rule = get_rule(self.rules, raw["module"], raw["event_name"])
        if not rule:
            return None
        attrs = raw["raw"]["attributes"]
        fields = event_fields(attrs, rule)
        index = rule.get("netuid_index")
        netuid = fields.get("netuid") if index is None else _number(attrs.get("netuid", fields.get("netuid")))
        if netuid is None and isinstance(attrs, dict):
            for key in ("netuid", "net_uid", "netUid", "netuid_index"):
                if key in attrs:
                    netuid = _number(attrs[key])
                    break
        if netuid is None and index is not None:
            vals = list(attrs.values())
            if 0 <= index < len(vals):
                netuid = _number(vals[index])
        raw_id = raw["raw_id"]
        event_id = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()
        summary = rule["summary_template"]
        if rule.get("id") == "network_registered" and netuid is not None:
            summary = f"SN{netuid} 已注册"
        elif rule.get("id") == "network_removed" and netuid is not None:
            summary = f"SN{netuid} 已从网络中移除"
        elif rule.get("id") == "dissolve_scheduled" and netuid is not None:
            summary = f"SN{netuid} 解散已排期"
        elif rule.get("id") in ("subnet_identity_set", "subnet_identity_removed") and netuid is not None:
            summary = f"SN{netuid} 身份信息已{('设置' if rule['id'].endswith('_set') else '移除')}，正在核验变更内容"
        elif rule.get("id") == "subnet_owner_changed" and netuid is not None:
            # Subtensor 的 change_subnet_owner_if_needed 在易主时发 SubnetOwnerChanged
            # {netuid, old_coldkey, new_coldkey}，这是「治理权挑战成功」的权威信号：
            # 事件自带 netuid（不用像冷键交换那样反查），摘要按规则第 39 条统一掩码。
            old_owner = str(fields.get("old_coldkey") or "")
            new_owner = str(fields.get("new_coldkey") or "")
            if old_owner and new_owner:
                summary = (
                    f"SN{netuid} 子网治理权易主：旧 owner {mask_address(old_owner)} → "
                    f"新 owner {mask_address(new_owner)}"
                )
            else:
                # 字段解不出时不能编造地址，也不能只说「已变更」——明确标注待核实。
                summary = f"SN{netuid} 子网治理权易主，新旧 owner 地址待核实"
        elif rule.get("id") == "subnet_owner_hotkey_set" and netuid is not None:
            summary = f"SN{netuid} 所有者热键已设置"
        elif rule.get("id") == "network_registration_queued":
            summary = "收到子网注册排队信息；该事件未提供已分配的子网编号"
        summary = _with_subnet_prefix(summary, netuid)
        return {
            "event_id": event_id,
            "network": self.network,
            "netuid": netuid,
            "event_type": rule["category"],
            "event_name": f"{raw['module']}.{raw['event_name']}",
            "source": "chain",
            "source_url": (
                "https://polkadot.js.org/apps/"
                "?rpc=wss%3A%2F%2Fentrypoint-finney.opentensor.ai%3A443"
                f"#/explorer/query/{block_hash}"
            ),
            "event_at": event_at,
            "summary": summary,
            "details": {
                "fields": fields,
                "rule_id": rule["id"],
                "rule_source": rule.get("evidence_source"),
            },
            "raw_data": raw["raw"],
            "block_number": height,
            "block_hash": block_hash,
            "event_index": raw["event_index"],
            "runtime_spec_version": spec_version,
            "chain_status": "observed",
            "enrichment_status": "pending" if rule.get("enrichment") != "none" else "complete",
            "confidence": rule.get("confidence", "high"),
        }

    def _worker_substrate(self) -> Any:
        cached = getattr(self._worker_local, "client", None)
        if cached and cached[0] == self._connection_generation:
            return cached[1]
        if cached:
            try:
                cached[1].close()
            except Exception:
                pass
        substrate = self._new_substrate()
        self._worker_local.client = (self._connection_generation, substrate)
        return substrate

    def _block_events(self, block_hash: str, substrate: Any | None = None) -> list[Any]:
        substrate = substrate or self.substrate
        substrate.init_runtime(block_hash=block_hash)
        return substrate.get_events(block_hash=block_hash)

    def _block_time(self, block_hash: str, substrate: Any | None = None) -> str:
        substrate = substrate or self.substrate
        try:
            value = substrate.query(module="Timestamp", storage_function="Now", block_hash=block_hash)
            return _timestamp(_json_value(value))
        except Exception:
            LOG.warning("Timestamp lookup failed at block %s; using observation time", block_hash)
            return now_iso()

    def _identity_snapshot(self, netuid: int, block_hash: str, substrate: Any | None = None) -> Any:
        substrate = substrate or self.substrate
        if not hasattr(substrate, "query"):
            raise RuntimeError("storage queries are unavailable")
        for storage in ("SubnetIdentitiesV3", "SubnetIdentitiesV2", "SubnetIdentities"):
            try:
                result = substrate.query(module="SubtensorModule", storage_function=storage,
                                         params=[netuid], block_hash=block_hash)
                value = _json_value(result)
                if value is not None:
                    return value
            except Exception:
                continue
        return None

    def sync_identity_repositories(self, block_hash: str | None = None,
                                   substrate: Any | None = None) -> int:
        """Import repositories explicitly registered in current subnet identities."""
        substrate = substrate or self.substrate
        if substrate is None or not hasattr(substrate, "query_map"):
            return 0
        imported = 0
        seen_repository_ids: set[int] = set()
        completed = False
        try:
            records = _scan_subnet_identities(substrate, block_hash)
            imported, seen_repository_ids = self._apply_identity_records(records, block_hash)
            completed = True
        except Exception:
            LOG.warning("Fast subnet identity scan failed; falling back to metadata decoding", exc_info=True)
        for storage_name in ("SubnetIdentitiesV3", "SubnetIdentitiesV2", "SubnetIdentities"):
            if completed:
                break
            try:
                kwargs: dict[str, Any] = {
                    "module": "SubtensorModule",
                    "storage_function": storage_name,
                }
                if block_hash:
                    kwargs["block_hash"] = block_hash
                entries = substrate.query_map(**kwargs)
                for netuid, identity in entries:
                    parsed = _identity_repository(identity)
                    number = _number(_json_value(netuid))
                    if number is None or parsed is None:
                        continue
                    owner, name = parsed
                    repository = self.store.upsert_chain_repository({
                        "network": self.network,
                        "netuid": number,
                        "owner": owner,
                        "name": name,
                        "html_url": f"https://github.com/{owner}/{name}",
                    })
                    seen_repository_ids.add(int(repository["repository_id"]))
                    imported += 1
                completed = True
                break
            except Exception:
                LOG.debug("Subnet identity storage %s was not iterable", storage_name, exc_info=True)
        if completed:
            self.store.reconcile_chain_repositories(self.network, seen_repository_ids)
        self.last_repository_sync = time.monotonic()
        return imported

    def _apply_identity_records(self, records: list[tuple[int, dict[str, str]]],
                                block_hash: str | None = None) -> tuple[int, set[int]]:
        imported = 0
        seen_repository_ids: set[int] = set()
        for netuid, identity in records:
            profile = _identity_to_profile(identity)
            self.store.upsert_subnet_profile_auto(
                self.network, int(netuid), profile, block_hash,
            )
            parsed = parse_github_repository(identity.get("github_repo"))
            if parsed is None:
                continue
            owner, name = parsed
            repository = self.store.upsert_chain_repository({
                "network": self.network,
                "netuid": int(netuid),
                "owner": owner,
                "name": name,
                "html_url": f"https://github.com/{owner}/{name}",
            })
            seen_repository_ids.add(int(repository["repository_id"]))
            imported += 1
        return imported, seen_repository_ids

    def start_repository_sync(self, block_hash: str | None) -> bool:
        with self._repository_sync_lock:
            if self._repository_sync_thread and self._repository_sync_thread.is_alive():
                return False
            self.last_repository_sync = time.monotonic()
            self.status("profile_sync", "running", {
                "message": "正在校对子网编号、名称和关联链接",
                "interval_seconds": self.profile_sync_seconds,
                "last_synced_at": self.last_profile_sync_at,
                "started_at": now_iso(),
            })
            self._repository_sync_thread = threading.Thread(
                target=self._sync_repositories_background,
                args=(block_hash,),
                name=f"repository-sync-{self.network}",
                daemon=True,
            )
            self._repository_sync_thread.start()
            return True

    def _sync_repositories_background(self, block_hash: str | None) -> None:
        try:
            records = _scan_subnet_identities_http(self.url, block_hash)
            _, seen_repository_ids = self._apply_identity_records(records, block_hash)
            self.store.reconcile_chain_repositories(self.network, seen_repository_ids)
            self.last_repository_sync = time.monotonic()
            self.last_profile_sync_at = now_iso()
            self.store.resolve_alerts("chain_repositories")
            self.status("profile_sync", "connected", {
                "message": "子网档案校对完成",
                "profiles_found": len(records),
                "repositories_found": len(seen_repository_ids),
                "last_synced_at": self.last_profile_sync_at,
                "interval_seconds": self.profile_sync_seconds,
            })
        except Exception as exc:
            self.last_repository_sync = 0.0
            LOG.exception("Could not import current subnet identity repositories")
            self.status("profile_sync", "degraded", {
                "message": "子网档案校对失败",
                "error": str(exc)[:400],
                "last_synced_at": self.last_profile_sync_at,
                "interval_seconds": self.profile_sync_seconds,
            })
            self.store.add_alert(
                "chain_repositories", "warning",
                f"子网仓库身份同步失败：{exc}"[:400],
            )

    def start_trading_sync(self, block_hash: str | None) -> None:
        with self._trading_sync_lock:
            if self._trading_sync_thread and self._trading_sync_thread.is_alive():
                return
            self.last_trading_sync = time.monotonic()
            self._trading_sync_thread = threading.Thread(
                target=self._sync_trading_background,
                args=(block_hash,),
                name=f"trading-sync-{self.network}",
                daemon=True,
            )
            self._trading_sync_thread.start()

    def _sync_trading_background(self, block_hash: str | None) -> None:
        try:
            records, height, shorts_enabled, shorts_storage = _scan_trading_states_http(
                self.url, block_hash
            )
            self._sync_shorts_state(shorts_enabled, shorts_storage, height, block_hash)
            current_netuids: set[int] = set()
            disabled_netuids = self.store.disabled_netuids(self.network)
            for record in records:
                current_netuids.add(int(record["netuid"]))
                self.store.ensure_subnet_profile(self.network, int(record["netuid"]))
                previous = self.store.get_trading_state(self.network, int(record["netuid"]))
                previous_source = previous.get("state_source") if previous else None
                self.store.set_trading_state(
                    network=self.network,
                    netuid=record["netuid"],
                    enabled=record["enabled"],
                    registration_block=record["registration_block"],
                    block_hash=record["block_hash"],
                    block_number=height,
                    emission_enabled=record.get("emission_enabled"),
                    emission_weights=record.get("emission_weights"),
                )
                if (
                    int(record["netuid"]) not in disabled_netuids
                    and previous is not None
                    and previous_source == "subtoken_enabled"
                ):
                    if previous["enabled"] != record["enabled"]:
                        self._emit_trading_change(record, previous, height)
                    previous_emission = previous.get("emission_enabled")
                    current_emission = record.get("emission_enabled")
                    if (
                        previous_emission is not None
                        and current_emission is not None
                        and bool(previous_emission) != bool(current_emission)
                    ):
                        self._emit_emission_change(record, previous, height)
                    # 排放比例调整：新值来自链上 SubnetEmissionWeights，旧值来自本地快照。
                    # 首次观察只建基线；只有变化达到 0.01 个百分点阈值才推送，过滤 rao 级噪声。
                    previous_weights = previous.get("emission_weights") if previous else None
                    current_weights = record.get("emission_weights")
                    if (
                        previous_weights
                        and current_weights
                        and len(previous_weights) == len(current_weights)
                        and _emission_weights_changed(previous_weights, current_weights)
                    ):
                        self._emit_emission_weights_change(record, previous, height)
            self.store.reconcile_subnet_profiles(self.network, current_netuids)
            self.last_trading_sync = time.monotonic()
            self.store.resolve_alerts("chain_trading")
        except Exception as exc:
            self.last_trading_sync = 0.0
            LOG.exception("Could not sync subnet trading states")
            self.store.add_alert(
                "chain_trading", "warning",
                f"交易开放状态同步失败：{exc}"[:400],
            )

    def _emit_emission_change(self, record: dict[str, Any], previous: dict[str, Any],
                              height: int) -> None:
        enabled = bool(record.get("emission_enabled"))
        event_id = hashlib.sha256(
            f"{self.network}:emission:{record['netuid']}:{record['block_hash']}:{enabled}".encode()
        ).hexdigest()
        event = {
            "event_id": event_id,
            "network": self.network,
            "netuid": int(record["netuid"]),
            "event_type": "排放开关",
            "event_name": "SubtensorModule.SubnetEmissionEnabled",
            "source": "chain",
            "source_url": (
                "https://polkadot.js.org/apps/"
                "?rpc=wss%3A%2F%2Fentrypoint-finney.opentensor.ai%3A443"
                f"#/explorer/query/{record['block_hash']}"
            ),
            "event_at": now_iso(),
            "summary": (
                f"SN{record['netuid']} 已开启子网排放"
                if enabled else f"SN{record['netuid']} 已关闭子网排放"
            ),
            "details": {
                "field": "SubnetEmissionEnabled",
                "previous": bool(previous.get("emission_enabled")),
                "current": enabled,
                "detection_method": "state_diff",
                "detected_at_block": height,
                "previous_observed_at": previous.get("emission_observed_at"),
            },
            "raw_data": {"record": record, "previous": previous},
            "block_number": height,
            "block_hash": record["block_hash"],
            "event_index": None,
            "chain_status": "observed",
            "enrichment_status": "complete",
            "confidence": "high",
        }
        stored, created = self.store.create_event(event)
        if created:
            self.publish(stored, "discovered")

    def _emit_emission_weights_change(self, record: dict[str, Any], previous: dict[str, Any],
                                      height: int) -> None:
        """把链上 SubnetEmissionWeights 的旧/新五槽权重转成一条排放比例调整推送。"""
        netuid = int(record["netuid"])
        current = record["emission_weights"]
        old = previous["emission_weights"]

        def percentage_map(weights: list[int]) -> dict[str, int]:
            return {
                label: _emission_weight_percent(weights[index])
                for index, label in EMISSION_SPLIT_LABELS
            }

        event_id = hashlib.sha256(
            f"{self.network}:emission-weights:{netuid}:{record['block_hash']}:"
            f"{','.join(str(value) for value in current)}".encode()
        ).hexdigest()
        event = {
            "event_id": event_id,
            "network": self.network,
            "netuid": netuid,
            "event_type": "排放比例调整",
            "event_name": "SubtensorModule.SubnetEmissionWeightsSet",
            "source": "chain",
            "source_url": (
                "https://polkadot.js.org/apps/"
                "?rpc=wss%3A%2F%2Fentrypoint-finney.opentensor.ai%3A443"
                f"#/explorer/query/{record['block_hash']}"
            ),
            "event_at": now_iso(),
            "summary": _emission_split_summary(netuid, old, current),
            "details": {
                "field": "SubnetEmissionWeights",
                "previous_weights": old,
                "current_weights": current,
                "previous_split": percentage_map(old),
                "current_split": percentage_map(current),
                "detection_method": "state_diff",
                "detected_at_block": height,
                "previous_observed_at": previous.get("emission_weights_observed_at"),
            },
            "raw_data": {"record": record, "previous": previous},
            "block_number": height,
            "block_hash": record["block_hash"],
            "event_index": None,
            "chain_status": "observed",
            "enrichment_status": "complete",
            "confidence": "high",
        }
        stored, created = self.store.create_event(event)
        if created:
            self.publish(stored, "discovered")

    def _sync_mainnet_block_liveness(self, best_height: int) -> None:
        """主网区块活性差分巡检（1.0.49）：停块告警 + 恢复出块重点事件。

        在 poll_once 成功读到 chain_getHeader 后调用，传入最新 best_height。
        用 wall-clock 时间差判断停滞（跨重启仍成立），阈值远大于正常出块间隔。
        """
        settings = self.store.get_cursor(MAINNET_BLOCK_SETTINGS_CURSOR) or {}
        enabled = bool(settings.get("enabled", True))
        cursor = self.store.get_cursor(MAINNET_BLOCK_CURSOR)
        now_ts = time.time()
        detected_at = now_iso()
        new_cursor, event = _mainnet_block_liveness_step(
            cursor, best_height, now_ts, detected_at,
            network=self.network, enabled=enabled,
        )
        if new_cursor != cursor:
            self.store.set_collector_state(MAINNET_BLOCK_CURSOR, new_cursor)
        if event is not None:
            stored, created = self.store.create_event(event)
            if created:
                self.publish(stored, "discovered")

    def _sync_shorts_state(self, enabled: bool | None, storage_name: str | None,
                           height: int, block_hash: str | None) -> None:
        """全网做空开关状态差分：未上线只建基线，false→true 才推送且幂等。"""
        cursor = self.store.get_cursor(SHORTS_ENABLED_CURSOR) or {}
        previous = cursor.get("enabled")
        # 当前 runtime 还没有该存储：记录一次基线，避免上线瞬间误判成“由关到开”。
        if enabled is None:
            if not cursor:
                self.store.set_collector_state(SHORTS_ENABLED_CURSOR, {
                    "enabled": False,
                    "status": "absent",
                    "observed_at": now_iso(),
                    "detected_at_block": height,
                })
            return
        if previous is None:
            # 首次观察到真实值，只建基线，不推送升级前的存量状态。
            self.store.set_collector_state(SHORTS_ENABLED_CURSOR, {
                "enabled": bool(enabled),
                "status": "observed",
                "storage": storage_name,
                "observed_at": now_iso(),
                "detected_at_block": height,
            })
            return
        if bool(previous) or not enabled:
            # 已开启过（含已推送）或本次仍关闭，均不重复推送。
            if previous != bool(enabled) or cursor.get("storage") != storage_name:
                self.store.set_collector_state(SHORTS_ENABLED_CURSOR, {
                    **cursor,
                    "enabled": bool(enabled),
                    "storage": storage_name,
                    "observed_at": now_iso(),
                    "detected_at_block": height,
                })
            return
        event_id = hashlib.sha256(
            f"{self.network}:shorts-enabled:{block_hash or height}".encode()
        ).hexdigest()
        event = {
            "event_id": event_id,
            "network": self.network,
            "netuid": 0,
            "event_type": "做空机制",
            "event_name": SHORTS_ENABLED_EVENT_NAME,
            "source": "chain",
            "source_url": (
                "https://polkadot.js.org/apps/"
                "?rpc=wss%3A%2F%2Fentrypoint-finney.opentensor.ai%3A443"
                f"#/explorer/query/{block_hash}"
            ),
            "event_at": now_iso(),
            "summary": "全网 做空机制已上线（协议级变更，无单一子网编号）",
            "details": {
                "field": storage_name or "ShortsEnabled",
                "previous": False,
                "current": True,
                "detection_method": "state_diff",
                "detected_at_block": height,
                "network_wide": True,
            },
            "raw_data": {
                "storage": storage_name,
                "block_hash": block_hash,
                "previous_state": cursor,
            },
            "block_number": height,
            "block_hash": block_hash,
            "event_index": None,
            "chain_status": "observed",
            "enrichment_status": "complete",
            "confidence": "high",
        }
        stored, created = self.store.create_event(event)
        self.store.set_collector_state(SHORTS_ENABLED_CURSOR, {
            **cursor,
            "enabled": True,
            "status": "observed",
            "storage": storage_name,
            "observed_at": now_iso(),
            "detected_at_block": height,
            "event_id": event_id,
        })
        if created:
            self.publish(stored, "discovered")

    def _emit_trading_change(self, record: dict[str, Any], previous: dict[str, Any],
                             height: int) -> None:
        enabled = bool(record["enabled"])
        event_id = hashlib.sha256(
            f"{self.network}:subtoken:{record['netuid']}:{record['block_hash']}:{enabled}".encode()
        ).hexdigest()
        event = {
            "event_id": event_id,
            "network": self.network,
            "netuid": int(record["netuid"]),
            "event_type": "交易开放",
            "event_name": "SubtensorModule.SubtokenEnabled",
            "source": "chain",
            "source_url": (
                "https://polkadot.js.org/apps/"
                "?rpc=wss%3A%2F%2Fentrypoint-finney.opentensor.ai%3A443"
                f"#/explorer/query/{record['block_hash']}"
            ),
            "event_at": now_iso(),
            "summary": (
                f"SN{record['netuid']} 已开放交易"
                if enabled else f"SN{record['netuid']} 已关闭交易"
            ),
            "details": {
                "field": "SubtokenEnabled",
                "previous": previous["enabled"],
                "current": enabled,
                "detection_method": "state_diff",
                "detected_at_block": height,
                "previous_observed_at": previous.get("observed_at"),
            },
            "raw_data": {"record": record, "previous": previous},
            "block_number": height,
            "block_hash": record["block_hash"],
            "event_index": None,
            "chain_status": "observed",
            "enrichment_status": "complete",
            "confidence": "high",
        }
        stored, created = self.store.create_event(event)
        if created:
            self.publish(stored, "discovered")

    def enrich_identity(self, event: dict[str, Any], parent_hash: str,
                        substrate: Any | None = None) -> dict[str, Any]:
        netuid = event.get("netuid")
        if netuid is None:
            return event
        before = self._identity_snapshot(int(netuid), parent_hash, substrate)
        after = self._identity_snapshot(int(netuid), event["block_hash"], substrate)
        details = dict(event.get("details", {}))
        details["identity_before"] = before
        details["identity_after"] = after
        if isinstance(after, dict):
            self.store.upsert_subnet_profile_auto(
                self.network,
                int(netuid),
                _identity_to_profile({
                    str(key): value for key, value in after.items()
                }),
                event.get("block_hash"),
            )
        changes = {}
        before_dict = before if isinstance(before, dict) else {}
        after_dict = after if isinstance(after, dict) else {}
        for key in sorted(set(before_dict) | set(after_dict)):
            if before_dict.get(key) != after_dict.get(key):
                changes[key] = {"before": before_dict.get(key), "after": after_dict.get(key)}
        details["identity_changes"] = changes
        if changes:
            name_change = next((value for key, value in changes.items() if key.casefold() in ("subnet_name", "name")), None)
            if name_change:
                event["summary"] = f"SN{netuid} 名称变更：{name_change.get('before') or '（无）'} → {name_change.get('after') or '（无）'}"
            else:
                keys = "、".join(changes)
                event["summary"] = f"SN{netuid} 身份信息已变更：{keys}"
        else:
            event["summary"] = f"SN{netuid} 身份信息已{'移除' if event['event_name'].endswith('SubnetIdentityRemoved') else '设置'}；状态差异未发现字段变化"
        event["details"] = details
        event["enrichment_status"] = "complete"
        event["last_enriched_at"] = now_iso()
        repository = parse_github_repository(
            _field_by_key(after_dict, ("github_repo", "github", "repo"))
        )
        if repository:
            owner, name = repository
            stored_repository = self.store.upsert_chain_repository({
                "network": self.network,
                "netuid": int(netuid),
                "owner": owner,
                "name": name,
                "html_url": f"https://github.com/{owner}/{name}",
            })
            self.store.deactivate_chain_repositories_for_netuid(
                self.network, int(netuid), int(stored_repository["repository_id"])
            )
        else:
            self.store.deactivate_chain_repositories_for_netuid(self.network, int(netuid))
        return event

    def _fetch_block(self, height: int, substrate: Any | None = None) -> dict[str, Any]:
        substrate = substrate or self._worker_substrate()
        block_hash_data = _result(substrate.rpc_request("chain_getBlockHash", [height]))
        if not block_hash_data:
            raise RuntimeError(f"RPC returned no block hash for height {height}")
        block_hash = str(block_hash_data)
        header = _result(substrate.rpc_request("chain_getHeader", [block_hash]))
        if not isinstance(header, dict):
            raise RuntimeError(f"Could not load header for block {height}")
        parent_hash = str(header.get("parentHash", ""))
        runtime = _result(substrate.rpc_request("state_getRuntimeVersion", [block_hash]))
        spec_version = int(runtime["specVersion"]) if runtime else None
        try:
            self._capture_runtime_metadata(substrate, block_hash, spec_version)
        except Exception as exc:
            self.store.add_alert(
                "chain_metadata", "warning",
                f"运行时元数据保存失败：{exc}"[:400],
            )
        events = self._block_events(block_hash, substrate)
        extrinsics: list[Any] = []
        if any(self._event_name(item, "event_name") == "StakeRemoved" for item in events):
            try:
                block = substrate.get_block(height)
                extrinsics = list((block or {}).get("extrinsics") or [])
            except Exception as exc:
                LOG.warning("Could not load extrinsics for instant stake transfer: %s", exc)
        block_at = self._block_time(block_hash, substrate)
        disabled_netuids = self.store.disabled_netuids(self.network)
        watched_addresses = self.store.watched_addresses_with_global_threshold(
            self.network, enabled_only=True
        )
        raws, mapped = self._map_block_events(
            events,
            watched_addresses=watched_addresses,
            disabled_netuids=disabled_netuids,
            block_hash=block_hash,
            height=height,
            spec_version=spec_version,
            event_at=block_at,
            extrinsics=extrinsics,
        )
        return {
            "height": height, "block_hash": block_hash, "parent_hash": parent_hash,
            "spec_version": spec_version, "raws": raws, "events": mapped,
        }

    def _map_block_events(self, events: list[Any], *, watched_addresses: list[dict[str, Any]],
                          disabled_netuids: set[int], block_hash: str, height: int,
                          spec_version: int | None, event_at: str,
                          extrinsics: list[Any] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        prepared: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        transfer_fallbacks = self._stake_transfer_fallbacks(extrinsics or [])
        stake_extrinsics: set[int] = set()
        for fallback, item in enumerate(events):
            event_index = self._event_index(item, fallback)
            raw = self._raw_record(item, block_hash, height, event_index)
            address_event = address_event_record(
                raw,
                network=self.network,
                watched_addresses=watched_addresses,
                block_hash=block_hash,
                height=height,
                spec_version=spec_version,
                event_at=event_at,
            )
            if address_event is not None and raw["event_name"] in {
                "StakeAdded", "StakeRemoved", "StakeTransferred", "StakeAndHotkeyTransferred",
            }:
                extrinsic_index = self._raw_extrinsic_index(raw)
                if extrinsic_index is not None:
                    stake_extrinsics.add(extrinsic_index)
            prepared.append((raw, address_event))

        # Some runtime stake transfers emit only StakeRemoved. Once the local
        # index confirms the destination coldkey, add a deterministic StakeAdded
        # event so the UI shows both source sell and destination buy.
        actual_added = {
            self._raw_stake_added_signature(raw)
            for raw, _ in prepared
            if raw["event_name"] == "StakeAdded"
        }
        synthetic_raw_ids: set[str] = set()
        for raw, address_event in list(prepared):
            if address_event is None or raw["event_name"] != "StakeRemoved":
                continue
            extrinsic_index = self._raw_extrinsic_index(raw)
            fallback = transfer_fallbacks.get(extrinsic_index)
            derived_raw = derived_stake_transfer_buy_raw(
                raw, self._stake_transfer_fallback(raw, fallback),
            )
            if derived_raw is None:
                continue
            if self._raw_stake_added_signature(derived_raw) in actual_added:
                continue
            derived_event = address_event_record(
                derived_raw,
                network=self.network,
                watched_addresses=watched_addresses,
                block_hash=block_hash,
                height=height,
                spec_version=spec_version,
                event_at=event_at,
            )
            if derived_event is None:
                continue
            prepared.append((derived_raw, derived_event))
            synthetic_raw_ids.add(str(derived_raw["raw_id"]))

        raws: list[dict[str, Any]] = []
        mapped: list[dict[str, Any]] = []
        for raw, address_event in prepared:
            synthetic = str(raw["raw_id"]) in synthetic_raw_ids
            if (
                address_event is not None
                and raw["module"] == "Balances"
                and raw["event_name"] == "Transfer"
                and self._raw_extrinsic_index(raw) in stake_extrinsics
            ):
                address_event = None
            raw_added = False
            if address_event is not None:
                if not synthetic:
                    raws.append(raw)
                mapped.append(address_event)
                raw_added = True
            if synthetic:
                continue
            normalized = self._event_record(raw, block_hash, height, spec_version, event_at)
            normalized_rule = str((normalized or {}).get("details", {}).get("rule_id") or "")
            lifecycle_event = normalized_rule in {
                "network_registered", "network_removed", "subnet_identity_set",
            }
            if normalized and (
                lifecycle_event
                or normalized.get("netuid") is None
                or int(normalized["netuid"]) not in disabled_netuids
            ):
                owner_tags = project_owner_tags_for_raw_event(raw, watched_addresses)
                if owner_tags:
                    normalized["summary"] = append_project_owner_suffix(
                        normalized.get("summary") or "", owner_tags
                    )
                    normalized_details = dict(normalized.get("details") or {})
                    normalized_details["project_owner_tags"] = owner_tags
                    normalized["details"] = normalized_details
                if not raw_added:
                    raws.append(raw)
                mapped.append(normalized)
        return raws, mapped

    @staticmethod
    def _stake_transfer_fallbacks(extrinsics: list[Any]) -> dict[int, dict[str, Any]]:
        found: dict[int, dict[str, Any]] = {}

        def walk(call: Any, extrinsic_hash: str) -> None:
            if not isinstance(call, dict):
                return
            if (
                call.get("call_module") == "SubtensorModule"
                and call.get("call_function") == "transfer_stake"
            ):
                args = {
                    str(arg.get("name") or ""): arg.get("value")
                    for arg in (call.get("call_args") or [])
                    if isinstance(arg, dict)
                }
                if args.get("destination_coldkey"):
                    found[current_index] = {
                        "destination_coldkey": str(args.get("destination_coldkey") or ""),
                        "hotkey": str(args.get("hotkey") or ""),
                        "origin_netuid": args.get("origin_netuid"),
                        "destination_netuid": args.get("destination_netuid"),
                        "alpha_amount": args.get("alpha_amount"),
                        "tx_hash": extrinsic_hash,
                    }
            walk(call.get("call"), extrinsic_hash)
            for arg in call.get("call_args") or []:
                if isinstance(arg, dict) and isinstance(arg.get("value"), dict):
                    walk(arg["value"], extrinsic_hash)

        for current_index, extrinsic in enumerate(extrinsics):
            if not isinstance(extrinsic, dict):
                continue
            walk(extrinsic.get("call"), str(extrinsic.get("extrinsic_hash") or ""))
        return found

    @staticmethod
    def _stake_transfer_fallback(
        raw: dict[str, Any], fallback: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if not fallback:
            return None
        values = (raw.get("raw") or {}).get("attributes") or {}
        def field(name: str, index: int) -> Any:
            if isinstance(values, dict):
                return values.get(name, values.get(str(index), values.get(index)))
            if isinstance(values, list) and 0 <= index < len(values):
                return values[index]
            return None
        try:
            return {
                "from_address": str(field("coldkey", 0) or ""),
                "to_address": str(fallback.get("destination_coldkey") or ""),
                "amount_rao": int(field("tao_amount", 2)),
                "netuid": int(fallback.get("origin_netuid")),
                "hotkey": str(fallback.get("hotkey") or field("hotkey", 1) or ""),
                "tx_hash": str(fallback.get("tx_hash") or ""),
            }
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _raw_stake_added_signature(raw: dict[str, Any]) -> tuple[str, str, int, int] | None:
        data = raw.get("raw") or {}
        values = data.get("attributes") or {}
        def field(name: str, index: int) -> Any:
            if isinstance(values, dict):
                return values.get(name, values.get(str(index), values.get(index)))
            if isinstance(values, list) and 0 <= index < len(values):
                return values[index]
            return None
        try:
            return (
                str(field("coldkey", 0) or ""),
                str(field("hotkey", 1) or ""),
                int(field("netuid", 4)),
                int(field("tao_amount", 2)),
            )
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _raw_extrinsic_index(raw: dict[str, Any]) -> int | None:
        data = raw.get("raw") or {}
        value = data.get("extrinsic_idx")
        if value is None and isinstance(data.get("value"), dict):
            value = data["value"].get("extrinsic_idx")
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _persist_block(self, fetched: dict[str, Any]) -> list[dict[str, Any]]:
        height = int(fetched["height"])
        block_hash = str(fetched["block_hash"])
        parent_hash = str(fetched["parent_hash"])
        spec_version = fetched.get("spec_version")
        raws = fetched["raws"]
        mapped = fetched["events"]
        created = self.store.process_chain_block(self.network, height, block_hash, parent_hash, spec_version, raws, mapped)
        for event in created:
            self.publish(event, "discovered")
            rule_id = (event.get("details") or {}).get("rule_id")
            netuid = event.get("netuid")
            if rule_id == "network_registered" and netuid is not None:
                self.store.reset_subnet_profile_for_registration(
                    self.network, int(netuid), archive_key=f"event:{event['event_id']}",
                )
                self.start_repository_sync(block_hash)
            elif rule_id == "network_removed" and netuid is not None:
                self.store.archive_subnet_profile(
                    self.network, int(netuid), "network_removed",
                    archive_key=f"event:{event['event_id']}",
                )
                self.store.deactivate_chain_repositories_for_netuid(
                    self.network, int(netuid)
                )
            if (
                rule_id in {"network_registered", "network_removed", "subnet_identity_set"}
                and netuid is not None
                and callable(self.subnet_lifecycle_callback)
            ):
                try:
                    self.subnet_lifecycle_callback(rule_id, int(netuid), dict(event))
                except Exception:
                    LOG.exception("Subnet lifecycle callback failed for SN%s", netuid)
            # 身份事件在新 runtime 下 attributes 可能解不出 netuid，仍然必须提交补全：
            # 补全任务会在链上按区块信息兜底定位子网，无法定位时也要给出明确结论并推送，
            # 不能让 summary 永远停在“正在核验变更内容”。
            if event.get("enrichment_status") == "pending":
                self._enrichment_executor.submit(self._enrich_and_update, event)
        self.last_spec_version = spec_version
        return created

    def _enrich_and_update(self, event: dict[str, Any]) -> None:
        try:
            substrate = self._worker_substrate()
            block_hash = event["block_hash"]
            rule_id = str((event.get("details") or {}).get("rule_id") or "")
            if rule_id == "coldkey_swapped":
                enriched = self.enrich_coldkey_swap(dict(event), block_hash, substrate)
            elif rule_id in COLDKEY_SWAP_ANNOUNCE_RULE_IDS:
                enriched = self.enrich_coldkey_swap_announcement(dict(event), block_hash, substrate)
            elif rule_id in {"subnet_identity_set", "subnet_identity_removed"} and event.get("netuid") is None:
                enriched = self.enrich_identity_without_netuid(dict(event), block_hash, substrate)
            else:
                header = _result(substrate.rpc_request("chain_getHeader", [block_hash]))
                parent_hash = str(header.get("parentHash", ""))
                enriched = self.enrich_identity(dict(event), parent_hash, substrate)
            patch = {
                "summary": enriched["summary"],
                "details": enriched.get("details", {}),
                "netuid": enriched.get("netuid", event.get("netuid")),
                "last_enriched_at": enriched.get("last_enriched_at", now_iso()),
                "enrichment_status": enriched.get("enrichment_status", "complete"),
            }
            updated = self.store.update_event(event["event_id"], "enriched", patch)
            if updated:
                self.publish(updated, "enriched")
        except Exception as exc:
            LOG.exception("Identity enrichment failed for %s", event.get("event_id"))
            failed = self.store.update_event(
                event["event_id"], "enrichment_failed",
                {"enrichment_status": "failed", "last_enriched_at": now_iso(),
                 "details": {**event.get("details", {}), "enrichment_error": str(exc)[:400]}},
            )
            if failed:
                self.publish(failed, "enrichment_failed")
            self.store.add_alert("chain_enrichment", "warning", f"身份补全失败：{exc}"[:400])

    def enrich_coldkey_swap(self, event: dict[str, Any], block_hash: str,
                            substrate: Any) -> dict[str, Any]:
        fields = (event.get("details") or {}).get("fields") or {}
        old_coldkey = str(fields.get("old_coldkey") or "")
        new_coldkey = str(fields.get("new_coldkey") or "")
        # 完成事件同时用旧、新冷键反查：旧键覆盖“事件块尚未迁移所有权”的情况，
        # 新键覆盖已完成迁移的情况，避免只用新键导致误报 SN未定位。
        netuids, source = self._coldkey_netuids(
            substrate, block_hash, [old_coldkey, new_coldkey],
        )
        if netuids:
            subnet_text = "、".join(f"SN{netuid}" for netuid in netuids)
            summary = (
                f"{subnet_text} 子网冷键交换：旧冷钥 {mask_address(old_coldkey)} → "
                f"目标冷钥 {mask_address(new_coldkey)}"
            )
        else:
            summary = (
                f"SN未定位 检测到冷键交换：旧冷钥 {mask_address(old_coldkey)} → "
                f"目标冷钥 {mask_address(new_coldkey)}；未定位到已登记子网所有权"
            )
        details = dict(event.get("details") or {})
        details.update({
            "affected_subnets": netuids,
            "coldkey_swap": {
                "old_coldkey": old_coldkey,
                "new_coldkey": new_coldkey,
            },
            "lookup": source,
        })
        return {
            "netuid": netuids[0] if len(netuids) == 1 else event.get("netuid"),
            "summary": summary,
            "details": details,
            "enrichment_status": "complete",
            "last_enriched_at": now_iso(),
        }

    def _coldkey_netuids(self, substrate: Any, block_hash: str,
                         candidates: list[str]) -> tuple[list[int], str]:
        """按候选冷键在事件块反查 SubnetOwner，返回 (netuid 列表, 命中来源)。

        发起类事件与完成事件都可能出现在所有权迁移前后：把发起方、旧冷键、新冷键
        都作为候选，能覆盖“事件块新冷键尚未成为 owner”的情况，避免误报 SN未定位。
        """
        wanted_strings = {str(value) for value in candidates if value}
        netuids: set[int] = set()
        source = "SubtensorModule.SubnetOwner at event block"
        try:
            for key, owner in substrate.query_map(
                module="SubtensorModule",
                storage_function="SubnetOwner",
                block_hash=block_hash,
            ):
                for candidate in wanted_strings:
                    if _account_equal(candidate, owner):
                        netuid = _number(getattr(key, "value", key))
                        if netuid is not None:
                            netuids.add(int(netuid))
                        break
        except Exception as exc:
            LOG.warning("SubnetOwner lookup failed at %s: %s", block_hash, exc)
        if not netuids:
            # 本地项目方台账兜底：主服务同步的 SNx 项目方冷键。
            try:
                watched = self.store.list_watched_addresses(self.network)
                for item in watched:
                    if str(item.get("address_role") or "") != "project_owner":
                        continue
                    book = str(item.get("library_book") or "")
                    match = re.match(r"^SN(\d+)", book)
                    if not match:
                        continue
                    if any(_account_equal(item.get("address"), candidate) for candidate in wanted_strings):
                        netuids.add(int(match.group(1)))
                if netuids:
                    source = "本地 SNx 项目方地址库兜底"
            except Exception as exc:
                LOG.warning("Local project-owner lookup failed: %s", exc)
        return sorted(netuids), source

    def enrich_coldkey_swap_announcement(self, event: dict[str, Any], block_hash: str,
                                         substrate: Any) -> dict[str, Any]:
        """给冷键交换“发起/重置/争议/清除”事件补上子网编号并推送明确结论。"""
        fields = (event.get("details") or {}).get("fields") or {}
        rule_id = str((event.get("details") or {}).get("rule_id") or "")
        actor = str(fields.get("who") or fields.get("coldkey") or "")
        new_hash = str(fields.get("new_coldkey_hash") or "")
        raw_value = (event.get("raw_data") or {}).get("value") or {}
        extrinsic_index = _number(raw_value.get("extrinsic_idx"))
        # 事件本身只有哈希；明文目标冷钥在同区块 announce_coldkey_swap_v2 的调用参数里。
        new_coldkey = announced_coldkey_from_block(
            substrate, event.get("block_number"), actor=actor,
            extrinsic_index=extrinsic_index,
        ) or str(fields.get("new_coldkey") or "")
        if not new_coldkey and actor:
            # 重置/争议/清除事件的 extrinsic 不带新冷钥，回查最初公告事件。
            new_coldkey = str(self.store.latest_announced_target(self.network, actor) or "")
        netuids, source = self._coldkey_netuids(
            substrate, block_hash, [actor, new_coldkey],
        )
        details = dict(event.get("details") or {})
        details.update({
            "affected_subnets": netuids,
            "coldkey_swap_announcement": {
                "actor": actor,
                "new_coldkey": new_coldkey,
                "new_coldkey_hash": new_hash,
            },
            "lookup": source,
        })
        target_text = (
            f"目标冷钥 {mask_address(new_coldkey)}" if new_coldkey else
            (f"目标冷钥哈希 {mask_address(new_hash)}，明文待核实" if new_hash else "目标冷钥待核实")
        )
        if netuids:
            subnet_text = "、".join(f"SN{netuid}" for netuid in netuids)
            action = {
                "coldkey_swap_announced": "项目方冷键交换已发起",
                "coldkey_swap_reset": "冷键交换发起已重置",
                "coldkey_swap_disputed": "冷键交换发起存在争议",
                "coldkey_swap_cleared": "冷键交换发起已清除",
            }.get(rule_id, "冷键交换状态变化")
            summary = (
                f"{subnet_text} {action}：旧冷钥 {mask_address(actor)} → {target_text}"
            )
            execution_block = _number(details.get("execution_block"))
            if execution_block:
                summary += f"，预计执行区块 {execution_block}"
        else:
            summary = (
                f"SN待核实 冷键交换状态变化：旧冷钥 {mask_address(actor)} → {target_text}；"
                "未在链上 SubnetOwner 或本地项目方库中定位到关联子网，需人工核实"
            )
        return {
            "netuid": netuids[0] if len(netuids) == 1 else event.get("netuid"),
            "summary": summary,
            "details": details,
            "enrichment_status": "complete",
            "last_enriched_at": now_iso(),
        }

    def enrich_identity_without_netuid(self, event: dict[str, Any], block_hash: str,
                                       substrate: Any) -> dict[str, Any]:
        """身份事件解不出 netuid 时，尽力从同区块 extrinsic 兜底，仍失败则明确标注。"""
        netuid = event.get("netuid")
        if netuid is None:
            try:
                block = substrate.get_block(int(event.get("block_number") or 0))
                for extrinsic in (block or {}).get("extrinsics") or []:
                    call = _result(extrinsic) if isinstance(extrinsic, dict) else None
                    if not isinstance(call, dict):
                        continue
                    if call.get("call_module") != "SubtensorModule":
                        continue
                    if call.get("call_function") not in {"set_subnet_identity", "set_identity"}:
                        continue
                    for arg in call.get("call_args") or []:
                        if str(arg.get("name") or "") == "netuid":
                            netuid = _number(_json_value(arg.get("value")))
                            break
                    if netuid is not None:
                        break
            except Exception as exc:
                LOG.warning("Identity netuid fallback from extrinsic failed: %s", exc)
        if netuid is None:
            details = dict(event.get("details") or {})
            details.update({
                "identity_netuid_unresolved": True,
                "lookup": "事件属性与同区块 extrinsic 均未解出 netuid",
            })
            event["summary"] = (
                f"{IDENTITY_NETUID_UNRESOLVED} 子网身份信息已变化，但本条事件未携带可解析的子网编号；"
                "已保留原始事件，需人工核实具体子网后再判断变更内容"
            )
            event["details"] = details
            event["enrichment_status"] = "complete"
            event["last_enriched_at"] = now_iso()
            return event
        # 拿兜底到的 netuid 重跑标准身份核验，产出真正的字段差异。
        event["netuid"] = int(netuid)
        parent_hash = ""
        try:
            header = _result(substrate.rpc_request("chain_getHeader", [block_hash]))
            parent_hash = str(header.get("parentHash", ""))
        except Exception as exc:
            LOG.warning("Header lookup for identity fallback failed: %s", exc)
        enriched = self.enrich_identity(dict(event), parent_hash, substrate)
        enriched.setdefault("netuid", int(netuid))
        return enriched

    def process_block(self, height: int) -> list[dict[str, Any]]:
        return self._persist_block(self._fetch_block(height))

    def _ensure_event_parser_backfill(self, *, backfill_blocks: int | None = None) -> None:
        """One-time rewind after fixing the dict-event parser.

        Older releases received plain dict events from the Substrate client but only
        normalized ScaleValue objects, so live chain events were silently skipped.
        Replaying a recent window restores the most recent missed address events.
        """

        state = self.store.get_cursor(EVENT_PARSER_STATE) or {}
        try:
            version = int(state.get("version") or 0)
        except (TypeError, ValueError):
            version = 0
        if version >= 2:
            return
        cursor = self.store.get_cursor(f"chain:{self.network}")
        if not cursor:
            self.store.set_collector_state(EVENT_PARSER_STATE, {
                "version": 2,
                "reason": "fresh event database",
                "updated_at": now_iso(),
            })
            return
        limit = EVENT_PARSER_BACKFILL_BLOCKS if backfill_blocks is None else max(0, int(backfill_blocks))
        if limit <= 0:
            self.store.set_collector_state(EVENT_PARSER_STATE, {
                "version": 2,
                "reason": "backfill disabled",
                "updated_at": now_iso(),
            })
            return
        best = self.rpc("chain_getHeader", [])
        if not isinstance(best, dict):
            raise RuntimeError("chain_getHeader returned no best header during parser backfill")
        target = _height(best)
        rewind_to = max(1, target - limit)
        anchor_height = rewind_to - 1
        if anchor_height < 1:
            self.store.set_collector_state(EVENT_PARSER_STATE, {
                "version": 2,
                "reason": "chain too short",
                "updated_at": now_iso(),
            })
            return
        anchor_hash = self.hash_at(anchor_height)
        anchor_header = self.rpc("chain_getHeader", [anchor_hash])
        anchor_version = self.version_at(anchor_hash)
        self.store.process_chain_block(
            self.network,
            anchor_height,
            anchor_hash,
            str((anchor_header or {}).get("parentHash", "")),
            anchor_version,
            [],
            [],
        )
        self.store.set_collector_state(EVENT_PARSER_STATE, {
            "version": 2,
            "reason": "dict event parser migration",
            "anchor_height": anchor_height,
            "rewind_to": rewind_to,
            "target_at_reset": target,
            "backfill_blocks": limit,
            "updated_at": now_iso(),
        })
        self.status("chain", "connected", {
            "network": self.network,
            "best_height": target,
            "last_processed": anchor_height,
            "finalized_height": None,
            "lag_blocks": max(0, target - anchor_height),
            "processed": 0,
            "syncing": True,
            "parser_backfill": True,
            "updated_at": now_iso(),
            "state": "connected",
        })
        LOG.info(
            "Rewound event cursor from %s to %s to replay %s blocks after dict-event parser fix",
            cursor.get("height"), anchor_height, limit,
        )

    def _report_progress(self, target: int, processed: int) -> None:
        fresh = self.store.get_cursor(f"chain:{self.network}") or {}
        current_height = int(fresh.get("height") or 0)
        self.status("chain", "connected", {
            "network": self.network,
            "best_height": target,
            "last_processed": current_height,
            "finalized_height": None,
            "spec_version": self.last_spec_version or fresh.get("spec_version"),
            "lag_blocks": max(0, target - current_height),
            "processed": processed,
            "syncing": current_height < target,
            "updated_at": now_iso(),
            "state": "connected",
        })

    def _ensure_lifecycle_backfill(self) -> None:
        """一次性回填身份核验停滞与冷键交换发起漏报（版本化状态避免重复）。"""
        state = self.store.get_cursor(LIFECYCLE_BACKFILL_STATE) or {}
        if int(state.get("version") or 0) >= LIFECYCLE_BACKFILL_VERSION:
            return
        identity_repaired = 0
        swaps_created = 0
        try:
            identity_repaired = self.backfill_pending_identity_events()
        except Exception as exc:
            LOG.warning("Pending identity backfill failed: %s", exc)
        try:
            swaps_created = self.backfill_announced_swaps()
        except Exception as exc:
            LOG.warning("Announced swaps backfill failed: %s", exc)
        self.store.set_collector_state(LIFECYCLE_BACKFILL_STATE, {
            "version": LIFECYCLE_BACKFILL_VERSION,
            "identity_repaired": identity_repaired,
            "swaps_created": swaps_created,
            "updated_at": now_iso(),
        })
        LOG.info("Lifecycle backfill done: identity=%d swaps=%d",
                 identity_repaired, swaps_created)
        # 独立版本号：即使上面的回填早已完成，升级后仍要修复历史消息里的哈希占位。
        target_state = self.store.get_cursor(COLDKEY_TARGET_REPAIR_STATE) or {}
        if int(target_state.get("version") or 0) < 1:
            repaired = 0
            try:
                repaired = self.repair_announced_swap_targets()
            except Exception as exc:
                LOG.warning("Announced swap target repair failed: %s", exc)
            self.store.set_collector_state(COLDKEY_TARGET_REPAIR_STATE, {
                "version": 1, "repaired": repaired, "updated_at": now_iso(),
            })
            LOG.info("Announced swap target repair done: %d", repaired)

    def backfill_pending_identity_events(self) -> int:
        """重新启动时把卡在“正在核验”的身份事件重新补全并推送结论。"""
        repaired = 0
        substrate = self._worker_substrate()
        for event in self.store.pending_identity_events(self.network):
            try:
                block_hash = str(event.get("block_hash") or "")
                if event.get("netuid") is None:
                    enriched = self.enrich_identity_without_netuid(dict(event), block_hash, substrate)
                else:
                    parent_hash = ""
                    if block_hash:
                        header = _result(substrate.rpc_request("chain_getHeader", [block_hash]))
                        parent_hash = str(header.get("parentHash", ""))
                    enriched = self.enrich_identity(dict(event), parent_hash, substrate)
                patch = {
                    "summary": enriched.get("summary", event.get("summary")),
                    "details": enriched.get("details", event.get("details")),
                    "netuid": enriched.get("netuid", event.get("netuid")),
                    "enrichment_status": enriched.get("enrichment_status", "complete"),
                    "last_enriched_at": now_iso(),
                }
                updated = self.store.update_event(event["event_id"], "enriched", patch)
                if updated:
                    self.publish(updated, "enriched")
                    repaired += 1
            except Exception as exc:
                LOG.warning("Identity backfill failed for %s: %s", event.get("event_id"), exc)
        return repaired

    def backfill_announced_swaps(self) -> int:
        """从链上 ColdkeySwapAnnouncements 回填未推送的“冷键交换发起”事件。

        历史发起事件可能发生在规则缺失时期而从未入库；直接读取链上当前待执行
        公告可以补齐 SN10 这类“已发起、等待执行”的事件并推送。
        """
        created = 0
        substrate = self._worker_substrate()
        try:
            announcements = substrate.query_map(
                module="SubtensorModule", storage_function=COLDKEY_SWAP_STORAGE,
            )
        except Exception as exc:
            LOG.warning("Coldkey swap announcements backfill failed: %s", exc)
            return 0
        watched = self.store.list_watched_addresses(self.network)
        for key, value in announcements or []:
            actor_raw = _json_value(getattr(key, "value", key))
            payload = _json_value(value)
            exec_block = None
            new_hash = ""
            if isinstance(payload, (list, tuple)) and len(payload) >= 1:
                exec_block = _number(payload[0])
                if len(payload) >= 2:
                    new_hash = str(payload[1] or "")
            elif isinstance(payload, dict):
                exec_block = _number(payload.get("execution_block") or payload.get("block"))
                new_hash = str(payload.get("new_coldkey_hash") or "")
            actor = str(actor_raw or "")
            if not actor or exec_block is None:
                continue
            # 只回填项目方/已监控冷键，避免把全网普通用户公告灌入事件流。
            relevant = [
                item for item in watched
                if _account_equal(item.get("address"), actor)
            ]
            if not relevant:
                continue
            raw_id = f"{self.network}:coldkey-swap-announced:{actor}:{exec_block}"
            if self.store.coldkey_swap_event_exists(self.network, raw_id):
                continue
            # 存储只给执行块，公告块按 5 天安全期反推，再读该块的 extrinsic 拿明文目标冷钥。
            announce_height = max(0, int(exec_block) - COLDKEY_SWAP_ANNOUNCE_LEAD_BLOCKS)
            new_coldkey = announced_coldkey_from_block(substrate, announce_height, actor=actor)
            netuids, source = self._coldkey_netuids(substrate, "", [actor, new_coldkey])
            netuid = netuids[0] if len(netuids) == 1 else None
            subnet_text = (
                "、".join(f"SN{n}" for n in netuids) if netuids else IDENTITY_NETUID_UNRESOLVED
            )
            target_text = (
                f"目标冷钥 {mask_address(new_coldkey)}" if new_coldkey else
                (f"目标冷钥哈希 {mask_address(new_hash)}，明文待核实" if new_hash else "目标冷钥待核实")
            )
            summary = (
                f"{subnet_text} 项目方冷键交换已发起：旧冷钥 {mask_address(actor)} → "
                f"{target_text}，预计执行区块 {exec_block}"
            )
            raw = {
                "raw_id": raw_id,
                "network": self.network,
                "height": int(exec_block),
                "block_hash": "",
                "event_index": 0,
                "module": "SubtensorModule",
                "event_name": "ColdkeySwapAnnounced",
                "raw": {
                    "height": int(exec_block),
                    "block_hash": "",
                    "module": "SubtensorModule",
                    "event_name": "ColdkeySwapAnnounced",
                    "attributes": {
                        "who": actor, "new_coldkey": new_coldkey,
                        "new_coldkey_hash": new_hash,
                    },
                    "value": {},
                },
            }
            event_at = now_iso()
            event = {
                "event_id": hashlib.sha256(raw_id.encode("utf-8")).hexdigest(),
                "network": self.network,
                "netuid": netuid,
                "event_type": "冷键交换",
                "event_name": "SubtensorModule.ColdkeySwapAnnounced",
                "source": "chain",
                "source_url": "",
                "event_at": event_at,
                "summary": summary,
                "details": {
                    "fields": {
                        "who": actor, "new_coldkey": new_coldkey,
                        "new_coldkey_hash": new_hash,
                    },
                    "rule_id": "coldkey_swap_announced",
                    "affected_subnets": netuids,
                    "execution_block": exec_block,
                    "coldkey_swap_announcement": {
                        "actor": actor, "new_coldkey": new_coldkey,
                        "new_coldkey_hash": new_hash,
                    },
                    "lookup": source,
                    "backfilled": True,
                },
                "raw_data": raw["raw"],
                "block_number": int(exec_block),
                "block_hash": "",
                "event_index": 0,
                "chain_status": "observed",
                "enrichment_status": "complete",
                "confidence": "high",
            }
            created_events = self.store.insert_synthetic_chain_events(
                self.network, int(exec_block), "", event_at, [raw], [event],
            )
            for created_event in created_events:
                self.publish(created_event, "discovered")
                created += 1
        return created

    def repair_announced_swap_targets(self) -> int:
        """一次性修复历史公告事件：把只有哈希的目标冷钥改成明文掩码地址。

        1.0.33 及以前的事件只写了 `new_coldkey_hash`；这里回读公告区块 extrinsic，
        把明文目标冷钥补进详情并重新推送一条 enriched 消息，不改写事件历史。
        """
        repaired = 0
        substrate = self._worker_substrate()
        for event in self.store.announced_swap_events_without_target(self.network):
            try:
                details = dict(event.get("details") or {})
                fields = dict(details.get("fields") or {})
                actor = str(fields.get("who") or "")
                raw_value = (event.get("raw_data") or {}).get("value") or {}
                extrinsic_index = _number(raw_value.get("extrinsic_idx"))
                block_number = _number(event.get("block_number"))
                if details.get("backfilled") and block_number:
                    block_number = max(0, block_number - COLDKEY_SWAP_ANNOUNCE_LEAD_BLOCKS)
                new_coldkey = announced_coldkey_from_block(
                    substrate, block_number, actor=actor, extrinsic_index=extrinsic_index,
                )
                if not new_coldkey:
                    continue
                patched = dict(event)
                patched["details"] = {
                    **details, "fields": {**fields, "new_coldkey": new_coldkey},
                }
                patched["block_number"] = block_number
                enriched = self.enrich_coldkey_swap_announcement(
                    patched, str(event.get("block_hash") or ""), substrate,
                )
                # 修复只针对目标地址，不能让原本已定位的子网退化成“待核实”。
                repaired_details = dict(enriched.get("details") or {})
                if (not repaired_details.get("affected_subnets")
                        and details.get("affected_subnets")
                        and event.get("netuid") is not None):
                    repaired_details["affected_subnets"] = details["affected_subnets"]
                    enriched["netuid"] = event["netuid"]
                    enriched["summary"] = str(enriched["summary"]).replace(
                        IDENTITY_NETUID_UNRESOLVED, f"SN{event['netuid']}", 1,
                    )
                    enriched["details"] = repaired_details
                updated = self.store.update_event(event["event_id"], "enriched", {
                    "summary": enriched["summary"],
                    "details": enriched.get("details", {}),
                    "netuid": enriched.get("netuid", event.get("netuid")),
                    "enrichment_status": "complete",
                    "last_enriched_at": now_iso(),
                })
                if updated:
                    self.publish(updated, "enriched")
                    repaired += 1
            except Exception as exc:
                LOG.warning("Announced swap target repair failed for %s: %s",
                            event.get("event_id"), exc)
        return repaired

    def poll_once(self) -> dict[str, Any]:
        best = self.rpc("chain_getHeader", [])
        if not isinstance(best, dict):
            raise RuntimeError("chain_getHeader returned no best header")
        target = _height(best)
        # 主网区块活性巡检（1.0.49）：仅在成功读到 best header 时评估，
        # 避免 RPC 自身故障时误报「主网停块」。
        self._sync_mainnet_block_liveness(target)
        cursor = self.store.get_cursor(f"chain:{self.network}")
        if not cursor:
            anchor_hash = self.hash_at(target)
            anchor_header = self.rpc("chain_getHeader", [anchor_hash])
            anchor_version = self.version_at(anchor_hash)
            self.store.process_chain_block(self.network, target, anchor_hash, str(anchor_header.get("parentHash", "")), anchor_version, [], [])
            LOG.info("Initialized live-only collection at Finney block %s", target)
            cursor = self.store.get_cursor(f"chain:{self.network}")
            self.start_repository_sync(anchor_hash)
        last = int(cursor["height"])
        if target >= last:
            current_hash = self.hash_at(last)
            if current_hash.lower() != str(cursor["hash"]).lower():
                common = self.store.find_common_block(self.network, self.hash_at, last)
                if common is None:
                    raise RuntimeError("Reorg passed the local chain anchor; manual collector recovery is required")
                for event in self.store.retract_after(self.network, int(common["height"])):
                    self.publish(event, "retracted")
                cursor = self.store.get_cursor(f"chain:{self.network}")
                last = int(cursor["height"])
        elif target < last:
            common = self.store.find_common_block(self.network, self.hash_at, min(target, last))
            if common is None:
                raise RuntimeError("Best chain is shorter than the local anchor; manual collector recovery is required")
            for event in self.store.retract_after(self.network, int(common["height"])):
                self.publish(event, "retracted")
            cursor = self.store.get_cursor(f"chain:{self.network}")
            last = int(cursor["height"])
        upper = min(target, last + self.max_blocks_per_poll)
        heights = list(range(last + 1, upper + 1))
        processed = 0
        if heights:
            try:
                # Use the already-initialized primary connection for the oldest block so
                # the first matching event reaches the panel before workers warm up.
                self._persist_block(self._fetch_block(heights[0], self.substrate))
                processed += 1
                self._report_progress(target, processed)
                futures = [self._executor.submit(self._fetch_block, height) for height in heights[1:]]
                for future in futures:
                    self._persist_block(future.result())
                    processed += 1
                    self._report_progress(target, processed)
            except Exception as exc:
                if self._state_was_discarded(exc) and last < target:
                    return self._recover_to_live_head(target, last, exc)
                raise
        finalized_hash = self.rpc("chain_getFinalizedHead", [])
        finalized_height = None
        if finalized_hash:
            finalized_header = self.rpc("chain_getHeader", [finalized_hash])
            finalized_height = _height(finalized_header)
            fresh_height = int((self.store.get_cursor(f"chain:{self.network}") or {}).get("height", 0))
            safe_finalized_height = min(finalized_height, fresh_height, target)
            for event in self.store.finalize_through(self.network, safe_finalized_height):
                self.publish(event, "finalized")
        fresh = self.store.get_cursor(f"chain:{self.network}") or {}
        self.store.resolve_alerts("chain")
        snapshot = {"network": self.network, "best_height": target, "last_processed": fresh.get("height"),
                    "finalized_height": safe_finalized_height if finalized_hash else None,
                    "spec_version": self.last_spec_version or fresh.get("spec_version"),
                    "lag_blocks": max(0, target - int(fresh.get("height", 0))), "processed": processed,
                    "updated_at": now_iso(), "state": "connected"}
        self.status("chain", "connected", snapshot)
        return snapshot

    @staticmethod
    def _state_was_discarded(exc: Exception) -> bool:
        message = str(exc).casefold()
        return (
            "state discarded" in message
            or "state already discarded" in message
            or "statediscarded" in message
            or "unknown block" in message
            or "unknownblock" in message
        )

    def _recover_to_live_head(self, target: int, previous_height: int,
                              error: Exception) -> dict[str, Any]:
        anchor_hash = self.hash_at(target)
        anchor_header = self.rpc("chain_getHeader", [anchor_hash])
        anchor_version = self.version_at(anchor_hash)
        self.store.process_chain_block(
            self.network, target, anchor_hash,
            str(anchor_header.get("parentHash", "")),
            anchor_version, [], [],
        )
        self.last_spec_version = anchor_version
        self.last_trading_sync = 0.0
        self.last_repository_sync = 0.0
        self.store.resolve_alerts("chain")
        self.store.add_log(
            "WARNING", "app.chain",
            (
                f"Historical state was discarded at block {previous_height + 1}; "
                f"fast-forwarded live cursor to {target}"
            ),
        )
        snapshot = {
            "network": self.network,
            "best_height": target,
            "last_processed": target,
            "finalized_height": target,
            "spec_version": anchor_version,
            "lag_blocks": 0,
            "processed": 0,
            "recovered": True,
            "previous_height": previous_height,
            "skipped_blocks": max(0, target - previous_height),
            "reason": str(error)[:300],
            "updated_at": now_iso(),
            "state": "connected",
        }
        self.status("chain", "connected", snapshot)
        LOG.warning(
            "Fast-forwarded Finney cursor from %s to %s because historical state was discarded",
            previous_height, target,
        )
        return snapshot

    def run(self, stop: Any) -> None:
        backoff = 1.0
        while not stop.is_set():
            try:
                if self.substrate is None:
                    self.connect()
                self._ensure_event_parser_backfill()
                self._ensure_lifecycle_backfill()
                if time.monotonic() - self.last_trading_sync >= 5:
                    self.start_trading_sync(None)
                self.poll_once()
                if time.monotonic() - self.last_repository_sync >= self.profile_sync_seconds:
                    self.start_repository_sync(None)
                backoff = 1.0
                stop.wait(self.poll_seconds)
            except Exception as exc:
                # 网关因超时重置/切换节点而重建连接时，挂起请求会收到
                # SharedChainResetError。这是内部状态迁移，既不是节点故障，
                # 也不需要记一条 critical 告警；丢掉旧句柄稍等重连即可。
                if isinstance(exc, SharedChainResetError):
                    LOG.info("Chain collector reconnecting after gateway reset: %s", exc)
                    self.substrate = None
                    self.status("chain", "connecting", {
                        "network": self.network,
                        "endpoint": self.url,
                        "reason": str(exc)[:200],
                        "updated_at": now_iso(),
                    })
                    backoff = 1.0
                    stop.wait(0.5)
                    continue
                LOG.exception("Chain collector error")
                self.status("chain", "degraded", {"error": str(exc), "updated_at": now_iso()})
                self.store.add_alert("chain", "critical", "RPC unavailable" if "connect" in str(exc).lower() else str(exc)[:400])
                try:
                    if self.substrate is not None:
                        self.substrate.close()
                except Exception:
                    pass
                self.substrate = None
                # RPC 故障计数统一由共享网关与健康巡检负责：这里再报一次会让
                # 同一次失败被记两遍，两次阈值瞬间踩满并误切换节点（1.0.52）。
                stop.wait(backoff)
                backoff = min(backoff * 2, 60.0)

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._enrichment_executor.shutdown(wait=False, cancel_futures=True)
        try:
            if self.substrate is not None:
                self.substrate.close()
        except Exception:
            pass
        self.substrate = None


def _field_by_key(value: Any, keys: tuple[str, ...]) -> Any:
    normalized = {key.casefold() for key in keys}
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).casefold() in normalized:
                return item
        for item in value.values():
            found = _field_by_key(item, keys)
            if found is not None:
                return found
    return None


def _account_equal(expected: Any, actual: Any) -> bool:
    expected_candidates = _account_candidates(expected)
    actual_candidates = _account_candidates(actual)
    return bool(expected_candidates.intersection(actual_candidates))


def _account_candidates(value: Any) -> set[str]:
    if value is None:
        return set()
    candidates: set[str] = set()
    raw_value = getattr(value, "value", value)
    for item in (
        value,
        raw_value,
        getattr(value, "ss58_address", None),
        getattr(value, "public_key", None),
    ):
        if item is None:
            continue
        if isinstance(item, bytes):
            candidates.add("0x" + item.hex())
            continue
        text = str(item).strip()
        if not text:
            continue
        candidates.add(text)
        if text.startswith("0x"):
            try:
                candidates.add("0x" + bytes.fromhex(text[2:]).hex())
            except ValueError:
                pass
    return candidates


def _identity_repository(value: Any) -> tuple[str, str] | None:
    plain = _json_value(value)
    return parse_github_repository(
        _field_by_key(plain, ("github_repo", "github", "repo"))
    )


X_URL = re.compile(
    r"https?://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,30})",
    re.IGNORECASE,
)


def _identity_to_profile(identity: dict[str, str]) -> dict[str, Any]:
    github_raw = str(identity.get("github_repo") or "").strip()
    github = parse_github_repository(github_raw)
    values = {
        "name": str(identity.get("subnet_name") or "").strip(),
        "github_url": f"https://github.com/{github[0]}/{github[1]}" if github else "",
        "github_raw": github_raw,
        "website_url": str(identity.get("subnet_url") or "").strip(),
        "x_url": _extract_x_url(identity),
        "discord_url": str(identity.get("discord") or "").strip(),
        "description": str(identity.get("description") or "").strip(),
        "logo_url": str(identity.get("logo_url") or "").strip(),
        "additional": str(identity.get("additional") or "").strip(),
    }
    values["_sources"] = {
        field: ("chain_identity.additional" if field == "x_url" else "chain_identity")
        for field, value in values.items()
        if value
    }
    return values


def _extract_x_url(identity: dict[str, str]) -> str:
    ordered = [
        identity.get("additional"),
        identity.get("description"),
        identity.get("subnet_url"),
    ]
    ordered.extend(
        value for key, value in identity.items()
        if key not in {"additional", "description", "subnet_url"}
    )
    for text in ordered:
        match = X_URL.search(str(text or ""))
        if match:
            return f"https://x.com/{match.group(1)}"
    for text in ordered:
        match = re.search(
            r"(?:^|\b)X\s*:\s*@([A-Za-z0-9_]{1,30})",
            str(text or ""),
            re.IGNORECASE,
        )
        if match:
            return f"https://x.com/{match.group(1)}"
    return ""


def _twox128(value: bytes) -> bytes:
    return b"".join(
        struct.pack("<Q", xxhash.xxh64(value, seed=seed).intdigest())
        for seed in (0, 1)
    )


def _scan_subnet_identities(substrate: Any, block_hash: str | None) -> list[tuple[int, dict[str, str]]]:
    """Read the current V3 identity map in two RPCs instead of one call per subnet."""
    if not block_hash:
        block_hash = _result(substrate.rpc_request("chain_getBlockHash", []))
    prefix = "0x" + (
        _twox128(b"SubtensorModule") + _twox128(b"SubnetIdentitiesV3")
    ).hex()
    keys = _result(substrate.rpc_request("state_getKeysPaged", [prefix, 1000, None, block_hash]))
    if not keys:
        return []
    batches: list[tuple[list[str], dict[str, str]]] = []
    for offset in range(0, len(keys), 100):
        batch = keys[offset:offset + 100]
        response = _result(substrate.rpc_request("state_queryStorageAt", [batch, block_hash]))
        changes = {}
        if isinstance(response, list) and response:
            changes = {
                str(key): str(value)
                for key, value in response[0].get("changes", [])
                if value
            }
        batches.append((batch, changes))
    records = []
    for batch, changes in batches:
        for key in batch:
            value = changes.get(key)
            if not value:
                continue
            netuid = int.from_bytes(bytes.fromhex(key[-4:]), "little")
            identity = _decode_identity_v3(value)
            if identity:
                records.append((netuid, identity))
    return records


def _scan_subnet_identities_http(url: str, block_hash: str | None) -> list[tuple[int, dict[str, str]]]:
    """Scan the identity map over the HTTP RPC endpoint without blocking event collection."""
    parsed = urlparse(url)
    scheme = {"ws": "http", "wss": "https"}.get(parsed.scheme, parsed.scheme)
    endpoint = urlunparse(parsed._replace(scheme=scheme))

    def rpc(method: str, params: list[Any]) -> Any:
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        request = urllib.request.Request(
            endpoint, data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "bittensor-event-monitor/0.1"},
        )
        last_error = None
        for _ in range(2):
            try:
                with open_direct(request, timeout=15) as response:
                    data = json.loads(response.read().decode("utf-8"))
                if data.get("error"):
                    raise RuntimeError(data["error"].get("message", "HTTP RPC error"))
                return data.get("result")
            except Exception as exc:
                last_error = exc
        raise RuntimeError(f"HTTP RPC failed: {last_error}")

    if not block_hash:
        block_hash = rpc("chain_getBlockHash", [])
    prefix = "0x" + (
        _twox128(b"SubtensorModule") + _twox128(b"SubnetIdentitiesV3")
    ).hex()
    keys = rpc("state_getKeysPaged", [prefix, 1000, None, block_hash]) or []
    records = []
    for offset in range(0, len(keys), 100):
        batch = keys[offset:offset + 100]
        response = rpc("state_queryStorageAt", [batch, block_hash]) or []
        changes = {
            str(key): str(value)
            for key, value in (response[0].get("changes", []) if response else [])
            if value
        }
        for key in batch:
            value = changes.get(key)
            if not value:
                continue
            netuid = int.from_bytes(bytes.fromhex(key[-4:]), "little")
            identity = _decode_identity_v3(value)
            if identity:
                records.append((netuid, identity))
    return records


def _scan_shorts_enabled_http(rpc: Any, block_hash: str) -> tuple[bool | None, str | None]:
    """探测全网做空开关。返回 (是否开启, 命中的存储名)；全部不存在返回 (None, None)。

    官方 PR #3268 尚未定稿，故依次尝试多个候选存储名；任一读到 SCALE bool 即返回。
    None 表示当前 runtime 还没有该存储（未上线），调用方据此只建基线不推送。
    """
    for name in SHORTS_ENABLED_STORAGE_CANDIDATES:
        # 带点号的候选是「pallet.Storage」格式（PR #3379: Lending.IsShortingEnabled）。
        pallet, _, storage_name = name.partition(".")
        key = "0x" + (
            _twox128(pallet.encode() if storage_name else b"SubtensorModule")
            + _twox128((storage_name or pallet).encode())
        ).hex()
        try:
            value = rpc("state_getStorage", [key, block_hash])
        except Exception:
            continue
        # ValueQuery<bool> 关闭时也会存 0x00，不能因为 value 是假值就跳过。
        if value is not None:
            try:
                raw = bytes.fromhex(str(value).removeprefix("0x"))
                if raw and raw[0] in (0, 1):
                    return bool(raw[0]), name
            except (TypeError, ValueError):
                continue
    return None, None


def _scan_trading_states_http(url: str, block_hash: str | None) -> tuple[list[dict[str, Any]], int, bool | None, str | None]:
    parsed = urlparse(url)
    scheme = {"ws": "http", "wss": "https"}.get(parsed.scheme, parsed.scheme)
    endpoint = urlunparse(parsed._replace(scheme=scheme))

    def rpc(method: str, params: list[Any]) -> Any:
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        request = urllib.request.Request(
            endpoint, data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "bittensor-event-monitor/0.1"},
        )
        with open_direct(request, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))
        if data.get("error"):
            raise RuntimeError(data["error"].get("message", "HTTP RPC error"))
        return data.get("result")

    if not block_hash:
        block_hash = rpc("chain_getBlockHash", [])
    header = rpc("chain_getHeader", [block_hash])
    height = int(header["number"], 16)

    def read_map(storage_name: str) -> dict[int, str]:
        prefix = "0x" + (
            _twox128(b"SubtensorModule") + _twox128(storage_name.encode())
        ).hex()
        keys = rpc("state_getKeysPaged", [prefix, 1000, None, block_hash]) or []
        values: dict[int, str] = {}
        for offset in range(0, len(keys), 100):
            batch = keys[offset:offset + 100]
            response = rpc("state_queryStorageAt", [batch, block_hash]) or []
            for key, value in (response[0].get("changes", []) if response else []):
                if value:
                    values[int.from_bytes(bytes.fromhex(key[-4:]), "little")] = value
        return values

    trading_flags = read_map("SubtokenEnabled")
    emission_flags = read_map("SubnetEmissionEnabled")
    emission_weight_values = read_map("SubnetEmissionWeights")
    registered = read_map("NetworkRegisteredAt")
    records = []
    for netuid, raw_registration in registered.items():
        value = trading_flags.get(netuid)
        raw = bytes.fromhex(value.removeprefix("0x")) if value else b"\x00"
        emission_value = emission_flags.get(netuid)
        emission_raw = (
            bytes.fromhex(emission_value.removeprefix("0x"))
            if emission_value else b"\x00"
        )
        registration_block = (
            int.from_bytes(bytes.fromhex(raw_registration.removeprefix("0x")), "little")
            if raw_registration else None
        )
        records.append({
            "netuid": netuid,
            "enabled": bool(raw and raw[0]),
            "emission_enabled": bool(emission_raw and emission_raw[0]),
            "emission_weights": _decode_emission_weights(emission_weight_values.get(netuid)),
            "registration_block": registration_block,
            "block_hash": block_hash,
        })
    shorts_enabled, shorts_storage = _scan_shorts_enabled_http(rpc, block_hash)
    return records, height, shorts_enabled, shorts_storage


def _decode_identity_v3(value: str) -> dict[str, str] | None:
    names = (
        "subnet_name", "github_repo", "subnet_contact", "subnet_url",
        "discord", "description", "logo_url", "additional",
    )
    data = bytes.fromhex(value[2:] if value.startswith("0x") else value)
    offset = 0
    decoded = {}
    for name in names:
        length, offset = _decode_compact(data, offset)
        end = offset + length
        if end > len(data):
            return None
        decoded[name] = data[offset:end].decode("utf-8", errors="replace")
        offset = end
    if offset != len(data):
        return None
    return decoded


def _decode_compact(data: bytes, offset: int) -> tuple[int, int]:
    first = data[offset]
    mode = first & 0b11
    if mode == 0:
        return first >> 2, offset + 1
    if mode == 1:
        return int.from_bytes(data[offset:offset + 2], "little") >> 2, offset + 2
    if mode == 2:
        return int.from_bytes(data[offset:offset + 4], "little") >> 2, offset + 4
    width = (first >> 2) + 4
    return int.from_bytes(data[offset + 1:offset + 1 + width], "little"), offset + 1 + width
