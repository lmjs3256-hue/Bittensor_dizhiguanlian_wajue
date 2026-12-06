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

# All root/sudo-settable parameters of the Lending pallet (PR #3379). Field order and
# types are transcribed verbatim from pallets/lending/src/params.rs at b0bfd1d8;
# the storage names/QueryKind come from pallets/lending/src/lib.rs at the same commit.
# SCALE decoding is positional, so an order change here silently reads wrong values.
SHORT_PARAM_FIELDS = ("cover_bps", "max_short_share_bps", "max_short_duration_blocks")
LONG_PARAM_FIELDS = ("dump_cover_bps", "max_long_share_bps", "max_long_duration_blocks")
LENDING_PARAM_FIELDS = (
    "min_notional",
    "apr_bps",
    "yield_margin_bps",
    "rate_cap_bps",
    "charge_interval_blocks",
)
WORK_BUDGET_FIELDS = ("max_charges_per_block", "max_expiries_per_block")

DEFAULT_LONG_PARAMS: dict[str, int] = {
    "dump_cover_bps": 10_000,
    "max_long_share_bps": 100,
    "max_long_duration_blocks": 50_400,
}
DEFAULT_LENDING_PARAMS: dict[str, int] = {
    "min_notional": DEFAULT_MIN_NOTIONAL_RAO,
    "apr_bps": 2_000,
    "yield_margin_bps": 500,
    "rate_cap_bps": 20_000,
    "charge_interval_blocks": 1_800,
}
DEFAULT_WORK_BUDGETS: dict[str, int] = {
    "max_charges_per_block": 32,
    "max_expiries_per_block": 16,
}
# Runtime constants from runtime/src/lib.rs (not root-settable; clamps WorkBudgetsStore).
RUNTIME_HARD_LIMITS: dict[str, int] = {
    "max_charges_per_block": 64,
    "max_expiries_per_block": 16,
    "max_positions_per_holder": 32,
}

SWITCH_STORAGES = (
    "IsShortingEnabled",
    "IsLongingEnabled",
    "IsBuyLongingEnabled",
)

# Chinese labels + units for the read-only parameter table in the UI.
PARAM_DISPLAY: dict[str, tuple[str, str, str]] = {
    "IsShortingEnabled": ("做空开关", "开关", "set_is_shorting_enabled"),
    "IsLongingEnabled": ("做多开关", "开关", "set_is_longing_enabled"),
    "IsBuyLongingEnabled": ("买入做多开关", "开关", "set_is_buy_longing_enabled"),
    "cover_bps": ("抵押覆盖倍数", "bps（10000=1 倍）", "set_short_params"),
    "max_short_share_bps": ("做空额度上限比例", "bps（100=1%）", "set_short_params"),
    "max_short_duration_blocks": ("做空最长持仓", "区块（50400=7 天）", "set_short_params"),
    "dump_cover_bps": ("做多砸盘覆盖", "bps（10000=1 倍）", "set_long_params"),
    "max_long_share_bps": ("做多额度上限比例", "bps（100=1%）", "set_long_params"),
    "max_long_duration_blocks": ("做多最长持仓", "区块（50400=7 天）", "set_long_params"),
    "min_notional": ("最小开仓规模", "rao TAO（1e9=1 TAO）", "set_lending_params"),
    "apr_bps": ("基准年化利率", "bps（2000=20%）", "set_lending_params"),
    "yield_margin_bps": ("质押收益加成", "bps（500=5 个百分点）", "set_lending_params"),
    "rate_cap_bps": ("利率封顶", "bps（20000=200%）", "set_lending_params"),
    "charge_interval_blocks": ("计息间隔", "区块（1800≈4 小时）", "set_lending_params"),
    "max_charges_per_block": ("每块计息数上限", "笔/区块", "set_work_budgets"),
    "max_expiries_per_block": ("每块到期数上限", "笔/区块", "set_work_budgets"),
}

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


def _raw_bytes(value: Any) -> bytes | None:
    if value is None:
        return None
    try:
        raw = bytes.fromhex(str(value).removeprefix("0x"))
    except (TypeError, ValueError):
        return None
    return raw or None


def _is_present(value: Any) -> bool:
    """A storage is present only if it decoded to at least one byte.

    An undeployed pallet may answer either null or an empty ``0x`` string; both must
    mean "not on chain", otherwise we would claim Lending is live from an empty slot.
    """

    return _raw_bytes(value) is not None


def decode_u32_tuple(value: Any, fields: tuple[str, ...]) -> dict[str, int] | None:
    """Decode a SCALE struct made of consecutive little-endian u32 fields."""

    raw = _raw_bytes(value)
    if raw is None or len(raw) < 4 * len(fields):
        return None
    return {
        name: int.from_bytes(raw[index * 4 : index * 4 + 4], "little", signed=False)
        for index, name in enumerate(fields)
    }


def decode_short_params(value: Any) -> dict[str, int] | None:
    """Decode ShortParams { cover_bps, max_short_share_bps, max_short_duration_blocks }."""

    return decode_u32_tuple(value, SHORT_PARAM_FIELDS)


def decode_long_params(value: Any) -> dict[str, int] | None:
    """Decode LongParams { dump_cover_bps, max_long_share_bps, max_long_duration_blocks }."""

    return decode_u32_tuple(value, LONG_PARAM_FIELDS)


def decode_lending_params(value: Any) -> dict[str, int] | None:
    """Decode LendingParams { min_notional: u64, then four u32 } — 24 bytes (params.rs)."""

    raw = _raw_bytes(value)
    if raw is None or len(raw) < 8 + 4 * (len(LENDING_PARAM_FIELDS) - 1):
        return None
    result = {"min_notional": int.from_bytes(raw[:8], "little", signed=False)}
    for index, name in enumerate(LENDING_PARAM_FIELDS[1:], start=1):
        offset = 8 + (index - 1) * 4
        result[name] = int.from_bytes(raw[offset : offset + 4], "little", signed=False)
    return result


def decode_work_budgets(value: Any) -> dict[str, int] | None:
    """Decode WorkBudgets { max_charges_per_block: u32, max_expiries_per_block: u32 }."""

    return decode_u32_tuple(value, WORK_BUDGET_FIELDS)


def decode_min_notional(value: Any) -> int | None:
    """Backward-compatible: first field of LendingParams (u64 rao)."""

    params = decode_lending_params(value)
    return params["min_notional"] if params else None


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

    # Read every root-settable group. All four parameter structs are StorageValue<ValueQuery>
    # and the three switches are StorageValue<bool, ValueQuery>, so on an undeployed pallet
    # state_getStorage returns null — never treat that as "chain value is zero".
    switch_raw = {
        name: read(LENDING_PALLET, name, with_netuid=False) for name in SWITCH_STORAGES
    }
    short_params_raw = read(LENDING_PALLET, "ShortParamsStore", with_netuid=False)
    long_params_raw = read(LENDING_PALLET, "LongParamsStore", with_netuid=False)
    lending_params_raw = read(LENDING_PALLET, "LendingParamsStore", with_netuid=False)
    work_budgets_raw = read(LENDING_PALLET, "WorkBudgetsStore", with_netuid=False)
    proceeds_raw = read(LENDING_PALLET, "ShortProceedsTotal")

    def resolve_group(
        raw: Any, decoder: Callable[[Any], dict[str, int] | None], defaults: dict[str, int]
    ) -> tuple[dict[str, int], str]:
        decoded = decoder(raw)
        if decoded is not None:
            return decoded, "chain"
        return dict(defaults), ("default" if not _is_present(raw) else "unreadable")

    short_params, short_source = resolve_group(
        short_params_raw, decode_short_params, DEFAULT_SHORT_PARAMS
    )
    long_params, long_source = resolve_group(long_params_raw, decode_long_params, DEFAULT_LONG_PARAMS)
    lending_params, lending_source = resolve_group(
        lending_params_raw, decode_lending_params, DEFAULT_LENDING_PARAMS
    )
    budgets, budget_source = resolve_group(
        work_budgets_raw, decode_work_budgets, DEFAULT_WORK_BUDGETS
    )
    # Clamp exactly like Pallet::work_budgets() does with runtime constants.
    for name, hard_max in RUNTIME_HARD_LIMITS.items():
        if name in budgets:
            budgets[name] = min(budgets[name], hard_max)

    params = short_params  # calculation inputs keep their historical flat shape
    min_notional_rao = lending_params["min_notional"]
    used_rao = decode_u64(proceeds_raw)
    switch = decode_bool(switch_raw["IsShortingEnabled"])

    stored_groups = (
        short_params_raw,
        long_params_raw,
        lending_params_raw,
        work_budgets_raw,
        proceeds_raw,
        *switch_raw.values(),
    )
    lending_live = any(_is_present(value) for value in stored_groups)

    # One entry per root-settable parameter: value + where it came from + setter name.
    root_parameters: list[dict[str, Any]] = []

    def add_group(group: dict[str, int], source: str) -> None:
        for name, value in group.items():
            label, unit, setter = PARAM_DISPLAY[name]
            root_parameters.append(
                {
                    "name": name,
                    "label": label,
                    "value": value,
                    "unit": unit,
                    "source": source,
                    "setter": setter,
                }
            )

    for name in SWITCH_STORAGES:
        value = decode_bool(switch_raw[name])
        root_parameters.append(
            {
                "name": name,
                "label": PARAM_DISPLAY[name][0],
                "value": value,
                "unit": PARAM_DISPLAY[name][1],
                "source": "chain" if _is_present(switch_raw[name]) else "default",
                "setter": PARAM_DISPLAY[name][2],
            }
        )
    add_group(short_params, short_source)
    add_group(long_params, long_source)
    add_group(lending_params, lending_source)
    add_group(budgets, budget_source)

    notes: list[str] = []
    if not lending_live:
        notes.append(
            "Lending（PR #3379，计划 runtime 500）尚未在本链上线；所有 root 参数显示出厂值，"
            "已用额度按 0 计，仅供上线前评估。"
        )
    elif used_rao is None:
        notes.append("链上未读到 ShortProceedsTotal，已用额度按 0 计。")
    if switch is False:
        notes.append("链上 IsShortingEnabled = false：开关只挡新开仓，已有仓位照常结算。")
    if switch is None and lending_live:
        notes.append("链上未读到 IsShortingEnabled，无法确认是否已开放新开仓。")
    if short_source != "chain":
        notes.append("链上未读到 ShortParams，使用出厂参数 max_short_share_bps=100 (1%)。")
    for source, label in (
        (lending_source, "LendingParams"),
        (long_source, "LongParams"),
        (budget_source, "WorkBudgets"),
    ):
        if source == "unreadable":
            notes.append(f"链上 {label} 读取到无法解码的内容，已回退出厂值，请以链上为准。")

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
        "root_parameters": root_parameters,
        "group_sources": {
            "short": short_source,
            "long": long_source,
            "lending": lending_source,
            "work_budgets": budget_source,
        },
        "runtime_limits": dict(RUNTIME_HARD_LIMITS),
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
        "root_parameters": snapshot.get("root_parameters", []),
        "group_sources": snapshot.get("group_sources", {}),
        "runtime_limits": snapshot.get("runtime_limits", {}),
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
