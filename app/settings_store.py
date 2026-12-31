"""本机设置持久化（目前只存 Taostats API key）。

key 只落在这台电脑上，不上传、不回显：

- Windows 下优先用 DPAPI 加密（绑定当前 Windows 用户，拷到别的电脑解不开）；
- 加密不可用时退化成明文并打标记，保证离线环境仍能保存；
- 文件放在 ``data/settings.json``，可用环境变量 ``WALLET_LINK_SETTINGS`` 指定。

之所以要落盘：这个 key 以前只放在进程内存里，服务一重启（或换一份副本）
就丢了，页面不会拦，后端会静默退回本地索引，最后得到 0 个关联地址——
用户只会看到一张空表，很难判断是"没数据"还是"没配置"。
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import tempfile
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .config import DEFAULT_DATA_DIR


FILENAME = "settings.json"
_SECRET_FIELD = "taostats_api_key"
_DPAPI_ENTROPY = b"wallet-link-taostats-key"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


def settings_path() -> Path:
    override = os.getenv("WALLET_LINK_SETTINGS")
    if override:
        return Path(override)
    return DEFAULT_DATA_DIR / FILENAME


# -- Windows DPAPI -------------------------------------------------------
class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(data: bytes) -> tuple[_DataBlob, Any]:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _dpapi_protect(data: bytes) -> bytes | None:
    if os.name != "nt":
        return None
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        blob_in, _buffer = _make_blob(data)
        entropy, _entropy_buffer = _make_blob(_DPAPI_ENTROPY)
        blob_out = _DataBlob()
        ok = crypt32.CryptProtectData(
            ctypes.byref(blob_in),
            "wallet-link",
            ctypes.byref(entropy),
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:  # noqa: BLE001 - 加密失败就降级为明文，不影响主流程
        return None


def _dpapi_unprotect(data: bytes) -> bytes | None:
    if os.name != "nt":
        return None
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        blob_in, _buffer = _make_blob(data)
        entropy, _entropy_buffer = _make_blob(_DPAPI_ENTROPY)
        blob_out = _DataBlob()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(blob_in),
            None,
            ctypes.byref(entropy),
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:  # noqa: BLE001
        return None


# -- 读写 ---------------------------------------------------------------
def _read() -> dict[str, Any]:
    path = settings_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict[str, Any]) -> bool:
    path = settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(prefix=".settings-", dir=str(path.parent))
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as fp:
                json.dump(data, fp, ensure_ascii=False, indent=2)
                fp.write("\n")
            os.replace(temp_name, path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        return True
    except OSError:
        return False


_RATE_FIELD = "taostats_requests_per_minute"


def save_requests_per_minute(value: int) -> int:
    """保存每把 key 的每分钟额度（本地保护限速）。"""

    limit = max(1, min(int(value), 600))
    data = _read()
    data[_RATE_FIELD] = limit
    data["version"] = 1
    _write(data)
    return limit


def load_requests_per_minute() -> int | None:
    """读回保存过的额度；没保存过返回 None（沿用默认 5）。"""

    value = _read().get(_RATE_FIELD)
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return None
    return max(1, min(limit, 600))


def save_api_key(api_key: str) -> str:
    """保存 key，返回存储方式：``dpapi`` / ``plain`` / ``none``（写失败）。"""

    key = api_key.strip()
    if not key:
        return "none"
    protected = _dpapi_protect(key.encode("utf-8"))
    if protected is not None:
        record = {"enc": "dpapi", "data": base64.b64encode(protected).decode("ascii")}
    else:
        record = {"enc": "plain", "data": base64.b64encode(key.encode("utf-8")).decode("ascii")}
    data = _read()
    data["version"] = 1
    data[_SECRET_FIELD] = record
    if not _write(data):
        return "none"
    return record["enc"]


def load_api_key() -> str | None:
    record = _read().get(_SECRET_FIELD)
    if not isinstance(record, dict):
        return None
    raw = record.get("data")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        blob = base64.b64decode(raw.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError):
        return None
    if record.get("enc") == "dpapi":
        plain = _dpapi_unprotect(blob)
        if plain is None:
            return None
        try:
            return plain.decode("utf-8") or None
        except UnicodeDecodeError:
            return None
    try:
        return blob.decode("utf-8") or None
    except UnicodeDecodeError:
        return None


def storage_kind() -> str:
    """当前磁盘上的保存方式：``dpapi`` / ``plain`` / ``""``（未保存）。"""

    record = _read().get(_SECRET_FIELD)
    if not isinstance(record, dict):
        return ""
    value = record.get("enc")
    return value if value in {"dpapi", "plain"} else ""


def clear_api_key() -> None:
    data = _read()
    if _SECRET_FIELD not in data:
        return
    data.pop(_SECRET_FIELD, None)
    _write(data)


# -- 官方交易所名单同步状态 ------------------------------------------------
_EXCHANGE_SYNC_FIELD = "exchange_sync"


def load_exchange_sync_state() -> dict[str, Any]:
    """读取官方交易所名单的最近同步状态（时间、新增地址、待提示列表）。

    这不是机密信息，和 key 放在同一个 settings.json 里，随文件一起搬到
    别的电脑也能看出上次同步到哪一步。
    """

    state = _read().get(_EXCHANGE_SYNC_FIELD)
    return dict(state) if isinstance(state, dict) else {}


def save_exchange_sync_state(state: dict[str, Any]) -> bool:
    data = _read()
    data["version"] = 1
    data[_EXCHANGE_SYNC_FIELD] = dict(state or {})
    return _write(data)


# -- 子网项目方地址同步状态 ------------------------------------------------
_SUBNET_OWNER_SYNC_FIELD = "subnet_owner_sync"


def load_subnet_owner_sync_state() -> dict[str, Any]:
    """读取子网项目方最近一次同步状态（时间、新增、归档和待提示列表）。"""

    state = _read().get(_SUBNET_OWNER_SYNC_FIELD)
    return dict(state) if isinstance(state, dict) else {}


def save_subnet_owner_sync_state(state: dict[str, Any]) -> bool:
    data = _read()
    data["version"] = 1
    data[_SUBNET_OWNER_SYNC_FIELD] = dict(state or {})
    return _write(data)


# -- 扫描阈值（单边 / 累计 / 1 级关联最低 TAO） ------------------------------
_SCAN_THRESHOLDS_FIELD = "scan_thresholds"

# 默认就是页面出厂值：单边 1、累计 1、1 级关联 0（TAO）。
# 1 级关联填 0 表示「不限金额」，保留 0.9.7 及以前的历史行为：起始地址直连
# 的任何金额都算 1 级关联。填 1 或更高就能挡住「有人转一笔灰尘来蹭关联」。
# 把层级放大到 4～10 级时，浅层的零星小额会把结果灌满，用户会把单边/累计
# 两个值抬上去（例如 10 / 50），抬完还要每次重开页面重新填一遍太麻烦，所以
# 给一个显式的「保存」按钮落盘——只在用户点保存时写，不自动记住输入过程。
DEFAULT_SCAN_THRESHOLDS: dict[str, Any] = {
    "min_edge_tao": "1",
    "min_total_tao": "1",
    "min_direct_tao": "0",
}


def _clean_threshold(value: Any, fallback: str) -> str:
    """把阈值规整成十进制字符串；非法或负数一律回落 ``fallback``。

    用字符串而不是 float：阈值要和 ``LinkPolicy`` 的 ``Decimal`` 对齐，
    走 float 会出现 0.10000000000000001 这种写回页面的脏数字。
    """

    if value is None:
        return fallback
    text = str(value).strip()
    if not text:
        return fallback
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        return fallback
    if not number.is_finite() or number < 0:
        return fallback
    # 写成十进制普通写法（不带指数），并去掉多余的尾零：10.00 → 10、0.50 → 0.5。
    return format(number.normalize(), "f")


def load_scan_thresholds() -> dict[str, str]:
    """读取上次保存的三把金额尺；没保存过就是 1 / 1 / 0。

    老 settings.json 里只有前两个 key，第三个会拿到出厂值 0（不限金额），
    所以老用户升级后扫描结果不会突然变少。
    """

    raw = _read().get(_SCAN_THRESHOLDS_FIELD)
    values = dict(DEFAULT_SCAN_THRESHOLDS)
    if isinstance(raw, dict):
        for key in DEFAULT_SCAN_THRESHOLDS:
            values[key] = _clean_threshold(raw.get(key), DEFAULT_SCAN_THRESHOLDS[key])
    return values


def save_scan_thresholds(
    min_edge_tao: Any,
    min_total_tao: Any,
    min_direct_tao: Any = None,
) -> dict[str, str]:
    """保存三把金额尺，返回真正写入的值。

    非法输入（None、空、非数字、负数）**不覆盖**上次保存的值——用户误触
    「保存」时应该保持原设置，而不是被悄悄改成出厂值 1 / 1 / 0。
    第三个参数默认 None 是为了兼容历史调用方（只传单边/累计）。
    """

    current = load_scan_thresholds()
    values = {
        "min_edge_tao": _clean_threshold(min_edge_tao, current["min_edge_tao"]),
        "min_total_tao": _clean_threshold(min_total_tao, current["min_total_tao"]),
        "min_direct_tao": _clean_threshold(min_direct_tao, current["min_direct_tao"]),
    }
    data = _read()
    data["version"] = 1
    data[_SCAN_THRESHOLDS_FIELD] = values
    _write(data)
    return values


# -- 地址库巡检（自动发现新地址并入库） --------------------------------------
_WATCH_FIELD = "address_watch"
_WATCH_DEFAULTS_VERSION_FIELD = "address_watch_defaults_version"
_WATCH_DEFAULTS_VERSION = 1
_LEGACY_DEFAULT_WATCH_THRESHOLD = 30.0

# 0.9.0 起，逐地址问 API 的巡检整条链路已移除：地址的新往来全部由本地索引
# 流水线从链上 RPC 采到的转账里撞出来，零 Taostats 额度。配置只剩三个真正
# 还在起作用的项——阈值（累计多少 TAO 才入库）、自动入库开关、流水线开关。
# 旧的 key（interval_minutes / daily_budget / addresses_per_tick 等）留在
# 用户已有的 settings.json 里也无害：load 只读这里声明过的 key。
DEFAULT_WATCH_CONFIG: dict[str, Any] = {
    "threshold_tao": 15.0,
    "auto_import": True,
    # 本地索引流水线：拿本地索引的新块去撞地址库，命中即入库，零 API。
    "sweep_enabled": True,
    # 未达阈值候选最多保留多少天；避免几年前的零星往来与新转账一起凑门槛。
    "candidate_window_days": 30,
}


def _migrate_watch_defaults(data: dict[str, Any]) -> None:
    """把旧版未改动的默认 30 TAO 一次性迁到 15 TAO。

    迁移完成后写入版本标记；用户以后主动把阈值改回 30 TAO 时，后续读取
    必须尊重用户选择，不能每次都重新迁移。
    """

    try:
        current_version = int(data.get(_WATCH_DEFAULTS_VERSION_FIELD) or 0)
    except (TypeError, ValueError):
        current_version = 0
    if current_version >= _WATCH_DEFAULTS_VERSION:
        return

    raw = data.get(_WATCH_FIELD)
    if not isinstance(raw, dict):
        return

    watched = dict(raw)
    try:
        uses_legacy_default = (
            float(watched.get("threshold_tao")) == _LEGACY_DEFAULT_WATCH_THRESHOLD
        )
    except (TypeError, ValueError):
        uses_legacy_default = False
    if uses_legacy_default:
        watched["threshold_tao"] = DEFAULT_WATCH_CONFIG["threshold_tao"]

    data[_WATCH_FIELD] = watched
    data[_WATCH_DEFAULTS_VERSION_FIELD] = _WATCH_DEFAULTS_VERSION
    data["version"] = 1
    _write(data)


def load_watch_config() -> dict[str, Any]:
    data = _read()
    _migrate_watch_defaults(data)
    raw = data.get(_WATCH_FIELD)
    config = dict(DEFAULT_WATCH_CONFIG)
    if isinstance(raw, dict):
        for key in DEFAULT_WATCH_CONFIG:
            if key in raw:
                config[key] = raw[key]
    try:
        config["threshold_tao"] = max(0.0, float(config["threshold_tao"]))
    except (TypeError, ValueError):
        return dict(DEFAULT_WATCH_CONFIG)
    try:
        config["candidate_window_days"] = max(
            1, min(365, int(config["candidate_window_days"]))
        )
    except (TypeError, ValueError):
        config["candidate_window_days"] = DEFAULT_WATCH_CONFIG["candidate_window_days"]
    config["auto_import"] = bool(config["auto_import"])
    config["sweep_enabled"] = bool(config["sweep_enabled"])
    return config


def save_watch_config(config: dict[str, Any]) -> bool:
    merged = load_watch_config()
    for key in DEFAULT_WATCH_CONFIG:
        if key in config:
            merged[key] = config[key]
    merged = {key: merged[key] for key in DEFAULT_WATCH_CONFIG}
    data = _read()
    data["version"] = 1
    data[_WATCH_FIELD] = merged
    data[_WATCH_DEFAULTS_VERSION_FIELD] = _WATCH_DEFAULTS_VERSION
    return _write(data)


# -- 远程访问口令 ----------------------------------------------------------
# 甲方案下主机要监听 0.0.0.0 才能被 Tailscale / 局域网访问，这道口令就是
# 除「能连上这个网」之外的第二道门。它不是机密，和 key 放在同一个文件里，
# 换电脑时一起带走，等于把「哪些设备能进」也一起迁移过去。
_ACCESS_TOKEN_FIELD = "access_token"


def load_access_token() -> str | None:
    value = _read().get(_ACCESS_TOKEN_FIELD)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def save_access_token(token: str) -> bool:
    value = token.strip()
    if not value:
        return False
    data = _read()
    data["version"] = 1
    data[_ACCESS_TOKEN_FIELD] = value
    return _write(data)


# -- 多把 API key（key 池）--------------------------------------------------
#
# 单把 key 时，5 次/分钟的额度是硬上限，多人同时查会互相挤（先到的人占满、
# 后到的人直接 429）。多把 key 是唯一能线性扩容的办法。
#
# 存储形态：`settings.json` 的 `taostats_api_keys` 是一个数组，每项
# `{"enc": "dpapi"|"plain", "data": "<base64>", "label": "主号"}`。
# 每把 key **独立加密**，而不是把整个数组序列化后加密一次——这样将来要
# 单独删掉某一把时，不用解开全部再重新加密。
#
# 老字段 `taostats_api_key`（单个 key）保持兼容：读的时候如果新字段为空，
# 就把老字段当成池里唯一那把，用户升级后不用重新填。

_KEYS_FIELD = "taostats_api_keys"


def _encode_secret(secret: str) -> dict[str, str]:
    protected = _dpapi_protect(secret.encode("utf-8"))
    if protected is not None:
        return {"enc": "dpapi", "data": base64.b64encode(protected).decode("ascii")}
    return {"enc": "plain", "data": base64.b64encode(secret.encode("utf-8")).decode("ascii")}


def _decode_secret(record: Any) -> str | None:
    if not isinstance(record, dict):
        return None
    raw = record.get("data")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        blob = base64.b64decode(raw.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError):
        return None
    if record.get("enc") == "dpapi":
        plain = _dpapi_unprotect(blob)
        if plain is None:
            return None
        try:
            return plain.decode("utf-8") or None
        except UnicodeDecodeError:
            return None
    try:
        return blob.decode("utf-8") or None
    except UnicodeDecodeError:
        return None


_keys_lock = threading.Lock()


def _key_fingerprint(secret: str) -> str:
    """与 taostats._key_fingerprint 一致，用于按 id 定位停用状态。"""

    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:10]


def _save_api_keys_unlocked(entries: list[dict[str, Any]]) -> str:
    """保存 key 池（调用方须持有 ``_keys_lock``）。

    每项可带 ``disabled`` / ``disabled_reason``：额度耗尽的 key 停用后仍留在池里，
    重启服务时不会被自动重新选用。

    返回存储方式：有任一把用了明文就是 ``plain``，全加密是 ``dpapi``，
    什么都没存是 ``none``。
    """

    records: list[dict[str, Any]] = []
    encs: set[str] = set()
    for item in entries or []:
        secret = str((item or {}).get("key") or "").strip()
        if not secret:
            continue
        record: dict[str, Any] = _encode_secret(secret)
        record["label"] = str((item or {}).get("label") or "").strip()[:40]
        if (item or {}).get("disabled"):
            record["disabled"] = True
            record["disabled_reason"] = str((item or {}).get("disabled_reason") or "").strip()[:160]
        records.append(record)
        encs.add(str(record["enc"]))
    data = _read()
    data["version"] = 1
    if records:
        data[_KEYS_FIELD] = records
    else:
        data.pop(_KEYS_FIELD, None)
    # 同步老字段：让只认单个 key 的旧代码（导出、诊断）仍能工作；
    # 优先指向第一把未停用的 key，避免老路径死盯已耗尽的那把。
    active = next((r for r in records if not r.get("disabled")), None)
    if active:
        data[_SECRET_FIELD] = {"enc": active["enc"], "data": active["data"]}
    elif records:
        data[_SECRET_FIELD] = {
            "enc": records[0]["enc"],
            "data": records[0]["data"],
        }
    else:
        data.pop(_SECRET_FIELD, None)
    if not _write(data):
        return "none"
    if not records:
        return "none"
    return "plain" if "plain" in encs else "dpapi"


def save_api_keys(entries: list[dict[str, Any]]) -> str:
    """保存 key 池；与自动停用落盘共用一把锁，避免并发互相覆盖。"""

    with _keys_lock:
        return _save_api_keys_unlocked(entries)


def load_api_keys() -> list[dict[str, Any]]:
    """读出 key 池，返回 ``[{"key": "...", "label": "...", "disabled": ...}]``。

    新字段为空时回退到老的单 key 字段——升级用户不会突然"没配置 key"。
    """

    records = _read().get(_KEYS_FIELD)
    result: list[dict[str, Any]] = []
    if isinstance(records, list):
        for record in records:
            secret = _decode_secret(record)
            if not secret:
                continue
            label = ""
            disabled = False
            disabled_reason = ""
            if isinstance(record, dict):
                label = str(record.get("label") or "").strip()
                disabled = bool(record.get("disabled"))
                disabled_reason = str(record.get("disabled_reason") or "").strip()
            result.append(
                {
                    "key": secret,
                    "label": label,
                    "disabled": disabled,
                    "disabled_reason": disabled_reason,
                }
            )
    if result:
        return result
    single = load_api_key()
    if single:
        return [{"key": single, "label": "", "disabled": False, "disabled_reason": ""}]
    return []


def save_key_disabled(key_id: str, disabled: bool, reason: str = "") -> bool:
    """自动停用/恢复某把 key 并立即落盘；按 key 指纹匹配，不接触明文。"""

    with _keys_lock:
        return _save_key_disabled_unlocked(key_id, disabled, reason)


def _save_key_disabled_unlocked(key_id: str, disabled: bool, reason: str = "") -> bool:
    """更新单把 key 的停用状态（调用方须持有 ``_keys_lock``）。"""

    data = _read()
    records = data.get(_KEYS_FIELD)
    if not isinstance(records, list):
        return False
    changed = False
    for record in records:
        if not isinstance(record, dict):
            continue
        secret = _decode_secret(record)
        if not secret or _key_fingerprint(secret) != key_id:
            continue
        if disabled:
            record["disabled"] = True
            record["disabled_reason"] = str(reason or "").strip()[:160]
        else:
            record.pop("disabled", None)
            record.pop("disabled_reason", None)
        changed = True
        break
    if not changed:
        return False
    active = next((r for r in records if isinstance(r, dict) and not r.get("disabled")), None)
    fallback = next((r for r in records if isinstance(r, dict)), None)
    chosen = active or fallback
    if chosen:
        data[_SECRET_FIELD] = {"enc": chosen["enc"], "data": chosen["data"]}
    return _write(data)


def api_keys_storage_kind() -> str:
    """key 池的存储方式（诊断用）。"""

    records = _read().get(_KEYS_FIELD)
    if not isinstance(records, list) or not records:
        return storage_kind()
    encs = {str(r.get("enc")) for r in records if isinstance(r, dict)}
    if "plain" in encs:
        return "plain"
    return "dpapi" if "dpapi" in encs else ""


# -- 主网 RPC 节点自动切换（1.0.50） ---------------------------------------
_RPC_FAILOVER_FIELD = "rpc_failover"


def load_rpc_failover() -> dict[str, Any]:
    """读回当前 RPC 节点与自动切换设置；缺省返回空字典。"""

    with _keys_lock:
        state = _read().get(_RPC_FAILOVER_FIELD)
    return dict(state) if isinstance(state, dict) else {}


def save_rpc_failover(state: dict[str, Any]) -> bool:
    """原子更新 RPC 切换设置，复用 key 池锁避免整体读写互相覆盖。"""

    with _keys_lock:
        data = _read()
        data["version"] = 1
        data[_RPC_FAILOVER_FIELD] = dict(state or {})
        return _write(data)
