"""做空额度与价格冲击计算（只读、纯计算 + 链上快照读取）。

口径来源：RaoFoundation/subtensor PR #3379「Lending」在 commit b0bfd1d8 的
``docs/lending/SPEC-v2.3.md``（2026-12-05 最新草稿，计划 runtime 500）。
注意：网上仍能搜到的 PR #3211（25% LTV、100% 年息、无期限借贷金库）和
PR #3268（25% LTV、1 年期、15% 价格带）都已被这套设计取代，不要混用。

三个关键公式（spec 原文，忽略 swap 手续费）：

* 开仓额度：``ShortProceedsTotal + P_new ≤ s × (T₀ − P_new)``
  ⇒ ``ΣP ≤ T₀ × s / (1 + s)``，默认 ``s = 1%``（``max_short_share_bps=100``）。
* 抵押：``C + P ≥ M × max(P, q × spot)``，默认 ``M = 4``（``cover_bps=40000``）。
* 价格冲击：``spot_after / spot_before ≈ ((T₀ − P) / T₀)²``。
  开仓时链铸造 ``q`` alpha 并卖入池子，``q = P × A / (T₀ − P)``。

本模块只做查询和算术，不发起任何交易；未上线的存储一律显式标注“未上线”，
不把“读不到”当成“链上就是零”。
"""

from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any, Callable

RAO = 1_000_000_000
SUBTENSOR_PALLET = b"SubtensorModule"
LENDING_PALLET = b"Lending"

# The defaults below are the launch values in params.rs (PR #3379). Root can change
# all of them; whenever the chain value can be read it wins over these defaults.
DEFAULT_SHORT_PARAMS: dict[str, int] = {
    "cover_bps": 40_000,
    "max_short_share_bps": 100,
    "max_short_duration_blocks": 50_400,
}
DEFAULT_MIN_NOTIONAL_RAO = 10 * RAO

RpcCallable = Callable[[str, list[Any]], Any]


def twox128(value: bytes) -> bytes:
    """Substrate twox128 hasher used for the pallet/storage prefix.

    Same primitive as ``event_monitor.chain._twox128``: xxhash64 with seeds 0 and 1.
    Using a different hash here would silently read the wrong storage key.
    """

    import struct

    import xxhash

    return b"".join(
        struct.pack("<Q", xxhash.xxh64(value, seed=seed).intdigest())
        for seed in (0, 1)
    )


def storage_key(pallet: bytes, storage: str, netuid: int | None = None) -> str:
    """Build a storage key for an Identity-hashed map (netuid = u16 LE)."""

    key = bytearray(twox128(pallet) + twox128(storage.encode("utf-8")))
    if netuid is not None:
        key.extend(int(netuid).to_bytes(2, "little", signed=False))
    return "0x" + key.hex()


def decode_u64(value: Any) -> int | None:
    """Decode an SCALE u64 (8 bytes little-endian) hex value."""

    if value is None:
        return None
    try:
        raw = bytes.fromhex(str(value).removeprefix("0x"))
    except (TypeError, ValueError):
        return None
    if len(raw) < 8:
        return None
    return int.from_bytes(raw[:8], "little", signed=False)


def decode_bool(value: Any) -> bool | None:
    """Decode an SCALE bool; None means the storage does not exist on this runtime."""

    if value is None:
        return None
    try:
        raw = bytes.fromhex(str(value).removeprefix("0x"))
    except (TypeError, ValueError):
        return None
    return bool(raw[0]) if raw else None


def decode_short_params(value: Any) -> dict[str, int] | None:
    """Decode ShortParams { cover_bps: u32, max_short_share_bps: u32, max_short_duration_blocks: u32 }."""

    if value is None:
        return None
    try:
        raw = bytes.fromhex(str(value).removeprefix("0x"))
    except (TypeError, ValueError):
        return None
    if len(raw) < 12:
        return None
    names = ("cover_bps", "max_short_share_bps", "max_short_duration_blocks")
    return {
        name: int.from_bytes(raw[offset : offset + 4], "little", signed=False)
        for offset, name in zip((0, 4, 8), names)
    }


def decode_min_notional(value: Any) -> int | None:
    """Decode LendingParams.min_notional (first field, u64 rao)."""

    return decode_u64(value)


def _read_state(
    rpc: RpcCallable,
    pallet: bytes,
    storage: str,
    netuid: int | None,
    block_hash: str | None,
) -> Any:
    return rpc(
        "state_getStorage",
        [storage_key(pallet, storage, netuid), block_hash] if block_hash else [storage_key(pallet, storage, netuid)],
    )


def read_chain_snapshot(netuid: int, rpc: RpcCallable) -> dict[str, Any]:
    """Read pool reserves and lending state. No storage is silently treated as zero."""

    try:
        block_hash = rpc("chain_getBlockHash", [])
    except Exception:
        block_hash = None

    def read(pallet: bytes, storage: str, *, with_netuid: bool = True) -> Any:
        return _read_state(
            rpc,
            pallet,
            storage,
            netuid if with_netuid else None,
            block_hash,
        )

    tao_rao = decode_u64(read(SUBTENSOR_PALLET, "SubnetTAO"))
    alpha_rao = decode_u64(read(SUBTENSOR_PALLET, "SubnetAlphaIn"))
    if not tao_rao or not alpha_rao:
        raise ValueError(f"SN{netuid} 没有可用的池子储备（TAO={tao_rao}, alpha={alpha_rao}）")

    short_params_raw = read(LENDING_PALLET, "ShortParamsStore", with_netuid=False)
    lending_params_raw = read(LENDING_PALLET, "LendingParamsStore", with_netuid=False)
    proceeds_raw = read(LENDING_PALLET, "ShortProceedsTotal")
    switch_raw = read(LENDING_PALLET, "IsShortingEnabled", with_netuid=False)

    params = decode_short_params(short_params_raw) or dict(DEFAULT_SHORT_PARAMS)
    min_notional_rao = decode_min_notional(lending_params_raw) or DEFAULT_MIN_NOTIONAL_RAO
    used_rao = decode_u64(proceeds_raw)
    switch = decode_bool(switch_raw)
    lending_live = any(value is not None for value in (short_params_raw, proceeds_raw, switch_raw))

    notes: list[str] = []
    if not lending_live:
        notes.append(
            "Lending（PR #3379，计划 runtime 500）尚未在本链上线；额度按出厂参数估算，"
            "已用额度按 0 计，仅供上线前评估。"
        )
    elif used_rao is None:
        notes.append("链上未读到 ShortProceedsTotal，已用额度按 0 计。")
    if switch is False:
        notes.append("链上 IsShortingEnabled = false：开关只挡新开仓，已有仓位照常结算。")
    if switch is None and lending_live:
        notes.append("链上未读到 IsShortingEnabled，无法确认是否已开放新开仓。")
    if decode_short_params(short_params_raw) is None:
        notes.append("链上未读到 ShortParams，使用出厂参数 max_short_share_bps=100 (1%)。")

    return {
        "netuid": netuid,
        "block_hash": block_hash,
        "tao_rao": tao_rao,
        "alpha_rao": alpha_rao,
        "params": params,
        "min_notional_rao": min_notional_rao,
        "used_proceeds_rao": used_rao if used_rao is not None else 0,
        "used_proceeds_known": used_rao is not None,
        "shorting_enabled": switch,
        "lending_live": lending_live,
        "notes": notes,
    }


def _as_rao(amount_tao: Any) -> int:
    """Convert a user-supplied TAO amount to integer rao, rejecting junk input."""

    if amount_tao is None or isinstance(amount_tao, bool):
        raise ValueError("做空额度必须是数字")
    try:
        value = Decimal(str(amount_tao))
    except Exception as exc:  # noqa: BLE001 - Decimal accepts surprisingly many types
        raise ValueError("做空额度必须是数字") from exc
    if not value.is_finite() or value < 0:
        raise ValueError("做空额度必须大于等于 0")
    return int((value * RAO).to_integral_value(rounding=ROUND_DOWN))


def _impact(proceeds_rao: int, tao_reserve_rao: int) -> Decimal:
    if proceeds_rao <= 0:
        return Decimal(0)
    if proceeds_rao >= tao_reserve_rao:
        return Decimal(1)
    return Decimal(1) - (Decimal(tao_reserve_rao - proceeds_rao) / Decimal(tao_reserve_rao)) ** 2


def compute_scenario(*, proceeds_rao: int, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Compute the chain's open-short arithmetic for one proceeds amount P."""

    tao_rao = int(snapshot["tao_rao"])
    alpha_rao = int(snapshot["alpha_rao"])
    params = snapshot["params"]
    cover = Decimal(int(params["cover_bps"])) / Decimal(10_000)
    min_notional = int(snapshot["min_notional_rao"])
    used = int(snapshot["used_proceeds_rao"])
    share = Decimal(int(params["max_short_share_bps"])) / Decimal(10_000)

    total_cap_rao = int(
        (Decimal(tao_rao) * share / (Decimal(1) + share)).to_integral_value(
            rounding=ROUND_DOWN
        )
    )
    available_rao = max(0, total_cap_rao - used)

    if proceeds_rao <= 0:
        minted_rao = 0
        notional_rao = 0
        collateral_rao = 0
    else:
        if proceeds_rao >= tao_rao:
            raise ValueError("做空额度不能大于等于池子 TAO 储备")
        minted_rao = int(
            (Decimal(proceeds_rao) * alpha_rao / (tao_rao - proceeds_rao)).to_integral_value(
                rounding=ROUND_DOWN
            )
        )
        notional_rao = int(
            (Decimal(minted_rao) * tao_rao / alpha_rao).to_integral_value(
                rounding=ROUND_HALF_UP
            )
        )
        cover_rao = int((cover * max(Decimal(proceeds_rao), Decimal(notional_rao))).to_integral_value(rounding=ROUND_HALF_UP))
        collateral_rao = max(0, cover_rao - proceeds_rao)

    spot = Decimal(tao_rao) / Decimal(alpha_rao)
    factor = Decimal(1) - _impact(proceeds_rao, tao_rao)
    spot_after = spot * factor
    impact_percent = (_impact(proceeds_rao, tao_rao) * 100).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )

    warnings: list[str] = []
    if proceeds_rao and proceeds_rao < min_notional:
        warnings.append(
            f"低于最小开仓规模 {_tao(min_notional)} TAO（min_notional），链上会拒绝开仓。"
        )
    if used + proceeds_rao > total_cap_rao:
        warnings.append(
            f"本次开仓后已用额度 {_tao(used + proceeds_rao)} TAO 超过子网上限 "
            f"{_tao(total_cap_rao)} TAO，链上会拒绝开仓。"
        )
    if snapshot.get("shorting_enabled") is False:
        warnings.append("链上做空开关目前是关闭的；开启前不能新开仓。")
    if not snapshot.get("used_proceeds_known", True):
        warnings.append("已用额度来自本地假设（0），上线后请以链上 ShortProceedsTotal 为准。")
    if snapshot.get("shorting_enabled") is None and snapshot.get("lending_live"):
        warnings.append("未读到做空开关，无法确认当前是否允许新开仓。")

    return {
        "proceeds_tao": _tao(proceeds_rao),
        "minted_alpha": _tao(minted_rao),
        "spot_tao_per_alpha": _to_number(spot),
        "spot_after": _to_number(spot_after),
        "price_impact_percent": _to_number(impact_percent),
        "collateral_tao": _tao(collateral_rao),
        "cover_total_tao": _tao(collateral_rao + proceeds_rao),
        "notional_tao": _tao(notional_rao),
        "warnings": warnings,
    }


def quote(netuid: int, short_amount_tao: Any, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Build the full read-only quote for one subnet and one optional scenario."""

    tao_rao = int(snapshot["tao_rao"])
    alpha_rao = int(snapshot["alpha_rao"])
    share = Decimal(int(snapshot["params"]["max_short_share_bps"])) / Decimal(10_000)
    total_cap_rao = int(
        (Decimal(tao_rao) * share / (Decimal(1) + share)).to_integral_value(
            rounding=ROUND_DOWN
        )
    )
    used_rao = int(snapshot["used_proceeds_rao"])
    available_rao = max(0, total_cap_rao - used_rao)

    # "查询可做空额度" uses the remaining headroom as the scenario; if the user also
    # gives an amount, evaluate that amount instead and keep both results visible.
    capacity = compute_scenario(proceeds_rao=available_rao, snapshot=snapshot)
    scenario_input = short_amount_tao
    if scenario_input is None or (isinstance(scenario_input, str) and not scenario_input.strip()):
        scenario_rao = available_rao
        scenario_source = "available"
    else:
        scenario_rao = _as_rao(scenario_input)
        scenario_source = "input"
    scenario = compute_scenario(proceeds_rao=scenario_rao, snapshot=snapshot)

    return {
        "netuid": netuid,
        "block_hash": snapshot.get("block_hash"),
        "lending": {
            "live": bool(snapshot.get("lending_live")),
            "shorting_enabled": snapshot.get("shorting_enabled"),
            "used_proceeds_tao": _tao(used_rao),
            "used_proceeds_known": bool(snapshot.get("used_proceeds_known")),
            "params": {
                **snapshot["params"],
                "min_notional_tao": _tao(snapshot["min_notional_rao"]),
            },
        },
        "pool": {
            "tao": _tao(tao_rao),
            "alpha": _tao(alpha_rao),
            "spot_tao_per_alpha": _to_number(Decimal(tao_rao) / Decimal(alpha_rao)),
        },
        "capacity": {
            "total_cap_tao": _tao(total_cap_rao),
            "available_tao": _tao(available_rao),
            "utilization_percent": _to_number(
                (Decimal(used_rao) * 100 / total_cap_rao).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if total_cap_rao
                else Decimal(0)
            ),
            **{key: value for key, value in capacity.items() if key != "warnings"},
        },
        "scenario": {
            "source": scenario_source,
            **scenario,
        },
        "notes": list(snapshot.get("notes", []))
        + [
            "估算忽略 swap 手续费与同一区块内其他交易；实际成交价以链上 swap 为准。",
            "开仓检查使用的是区块开始时的池子储备，页面显示的是查询时最新区块的快照。",
        ],
    }


def _tao(rao: int | Decimal) -> float:
    return float((Decimal(rao) / Decimal(RAO)).quantize(Decimal("0.000000001"), rounding=ROUND_HALF_UP))


def _to_number(value: int | Decimal) -> float:
    return float(Decimal(value).quantize(Decimal("0.000000000001"), rounding=ROUND_HALF_UP))
