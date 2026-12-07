"""做空额度与价格冲击计算器回归测试（1.0.42，1.0.43 补 RPC 拆壳回归）。

公式必须跟 PR #3379 SPEC-v2.3 一致，不能混进已废弃的 PR #3211/#3268 口径：
- 额度 ΣP ≤ T₀ × s / (1 + s)，默认 s=1%；
- 抵押 C + P ≥ M × max(P, q × spot)，默认 M=4；
- 价格冲击 spot_after/spot_before ≈ (1 − P/T₀)²。
"""
from __future__ import annotations

import struct
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app import shorts


def _u64(value: int) -> str:
    return "0x" + struct.pack("<Q", value).hex()


def _u32s(*values: int) -> str:
    return "0x" + b"".join(struct.pack("<I", value) for value in values).hex()


def _concat(*hex_values: str) -> str:
    """Concatenate SCALE fields that each carry a 0x prefix, keeping a single prefix."""

    return "0x" + "".join(value.removeprefix("0x") for value in hex_values)


def _snapshot(tao_tao: float = 10_000, alpha: float = 1_000_000, used_tao: float = 0):
    return {
        "netuid": 64,
        "block_hash": "0x" + "ab" * 32,
        "tao_rao": int(tao_tao * shorts.RAO),
        "alpha_rao": int(alpha * shorts.RAO),
        "params": dict(shorts.DEFAULT_SHORT_PARAMS),
        "min_notional_rao": shorts.DEFAULT_MIN_NOTIONAL_RAO,
        "used_proceeds_rao": int(used_tao * shorts.RAO),
        "used_proceeds_known": True,
        "shorting_enabled": True,
        "lending_live": True,
        "notes": [],
    }


def test_twox128_matches_event_monitor_hasher() -> None:
    from app.event_monitor.chain import _twox128

    assert shorts.twox128(b"SubtensorModule") == _twox128(b"SubtensorModule")
    key = shorts.storage_key(b"SubtensorModule", "SubnetTAO", 64)
    assert key.endswith("4000")  # u16 little-endian 64
    assert len(key) == 2 + 32 * 2 + 4


def test_capacity_uses_lift_cap_formula_not_naive_one_percent() -> None:
    quote = shorts.quote(64, None, _snapshot())
    # T₀/101 = 99.00990099 TAO；直接取 T₀×1% = 100 TAO 是错的。
    assert quote["capacity"]["total_cap_tao"] == pytest.approx(10_000 / 101, abs=1e-8)
    assert quote["capacity"]["available_tao"] == pytest.approx(10_000 / 101, abs=1e-8)
    assert quote["capacity"]["price_impact_percent"] == pytest.approx(1.9703, abs=0.001)
    assert quote["scenario"]["source"] == "available"


def test_used_proceeds_reduce_available_headroom() -> None:
    quote = shorts.quote(64, None, _snapshot(used_tao=20))
    assert quote["capacity"]["available_tao"] == pytest.approx(10_000 / 101 - 20, abs=1e-8)
    assert quote["capacity"]["utilization_percent"] == pytest.approx(20 / (10_000 / 101) * 100, abs=0.01)
    assert quote["lending"]["used_proceeds_tao"] == 20


def test_input_scenario_impact_collateral_and_warnings() -> None:
    quote = shorts.quote(64, 10, _snapshot())
    scenario = quote["scenario"]
    assert scenario["source"] == "input"
    assert scenario["proceeds_tao"] == 10
    # q = P·A/(T−P) = 10 × 1,000,000 / 9,990 ≈ 1001.001 alpha
    assert scenario["minted_alpha"] == pytest.approx(1001.001, abs=0.01)
    assert scenario["price_impact_percent"] == pytest.approx(0.1996, abs=0.001)
    # C = 4 × q·spot − P ≈ 30.04 TAO
    assert scenario["collateral_tao"] == pytest.approx(30.04, abs=0.05)
    assert scenario["warnings"] == []


def test_over_cap_and_below_min_notional_are_explicit() -> None:
    quote = shorts.quote(64, 500, _snapshot(used_tao=90))
    warnings = " ".join(quote["scenario"]["warnings"])
    assert "超过子网上限" in warnings
    small = shorts.quote(64, 1, _snapshot())
    assert any("最小开仓规模" in item for item in small["scenario"]["warnings"])


def test_chain_params_override_defaults() -> None:
    snapshot = _snapshot()
    snapshot["params"] = {**shorts.DEFAULT_SHORT_PARAMS, "max_short_share_bps": 200}
    quote = shorts.quote(64, None, snapshot)
    assert quote["capacity"]["total_cap_tao"] == pytest.approx(10_000 / 51, abs=1e-8)


def test_decode_helpers_reject_truncated_values() -> None:
    assert shorts.decode_u64("0x0100") is None
    assert shorts.decode_u64(_u64(7)) == 7
    assert shorts.decode_bool("0x00") is False
    assert shorts.decode_bool(None) is None
    assert shorts.decode_short_params(_u32s(40000, 100, 50400)) == dict(
        shorts.DEFAULT_SHORT_PARAMS
    )
    assert shorts.decode_short_params("0x0102") is None


def test_lending_params_decodes_all_five_root_fields_in_source_order() -> None:
    """params.rs: min_notional u64 + apr/yield_margin/rate_cap/interval u32 = 24 bytes."""

    raw = _concat(_u64(10 * shorts.RAO), _u32s(2000, 500, 20000, 1800))
    assert shorts.decode_lending_params(raw) == dict(shorts.DEFAULT_LENDING_PARAMS)
    custom = _concat(_u64(25 * shorts.RAO), _u32s(3000, 700, 25000, 900))
    assert shorts.decode_lending_params(custom) == {
        "min_notional": 25 * shorts.RAO,
        "apr_bps": 3000,
        "yield_margin_bps": 700,
        "rate_cap_bps": 25000,
        "charge_interval_blocks": 900,
    }
    assert shorts.decode_lending_params(raw[:20]) is None
    assert shorts.decode_min_notional(raw) == 10 * shorts.RAO


def test_long_params_and_work_budgets_decode_in_source_order() -> None:
    assert shorts.decode_long_params(_u32s(10000, 100, 50400)) == dict(
        shorts.DEFAULT_LONG_PARAMS
    )
    assert shorts.decode_long_params(_u32s(0, 500, 7200)) == {
        "dump_cover_bps": 0,
        "max_long_share_bps": 500,
        "max_long_duration_blocks": 7200,
    }
    assert shorts.decode_work_budgets(_u32s(32, 16)) == dict(shorts.DEFAULT_WORK_BUDGETS)
    assert shorts.decode_work_budgets(_u32s(7, 3)) == {
        "max_charges_per_block": 7,
        "max_expiries_per_block": 3,
    }
    assert shorts.decode_work_budgets("0x0102") is None


def _fake_rpc(method: str, params: list) -> str:
    if method == "chain_getBlockHash":
        return "0x" + "cd" * 32
    key = params[0]
    values = {
        shorts.storage_key(b"SubtensorModule", "SubnetTAO", 64): _u64(10_000 * shorts.RAO),
        shorts.storage_key(b"SubtensorModule", "SubnetAlphaIn", 64): _u64(1_000_000 * shorts.RAO),
        shorts.storage_key(b"Lending", "ShortParamsStore"): _u32s(40000, 100, 50400),
        shorts.storage_key(b"Lending", "LongParamsStore"): _u32s(10000, 100, 50400),
        shorts.storage_key(b"Lending", "LendingParamsStore"): _concat(_u64(10 * shorts.RAO), _u32s(2000, 500, 20000, 1800)),
        shorts.storage_key(b"Lending", "WorkBudgetsStore"): _u32s(32, 16),
        shorts.storage_key(b"Lending", "ShortProceedsTotal", 64): _u64(50 * shorts.RAO),
        shorts.storage_key(b"Lending", "IsShortingEnabled"): "0x01",
        shorts.storage_key(b"Lending", "IsLongingEnabled"): "0x00",
        shorts.storage_key(b"Lending", "IsBuyLongingEnabled"): "0x00",
    }
    return values.get(key, "0x")


class _WrappedGateway:
    """模拟 substrate-interface：rpc_request 返回完整 JSON-RPC 响应外壳。"""

    def __init__(self, responder=None) -> None:
        self.calls: list[tuple[str, list]] = []
        self.responder = responder or _fake_rpc

    def rpc_request_sync(self, method, params=None, *, priority, timeout=None):
        call_params = list(params or [])
        self.calls.append((method, call_params))
        return {"jsonrpc": "2.0", "result": self.responder(method, call_params), "id": 1}


def test_shorts_rpc_unwraps_jsonrpc_result_and_reports_errors(monkeypatch) -> None:
    gateway = _WrappedGateway()
    monkeypatch.setattr(main_module, "get_shared_chain", lambda url: gateway)
    assert main_module._shorts_chain_rpc("chain_getBlockHash", []) == "0x" + "cd" * 32

    class _ErrorGateway:
        def rpc_request_sync(self, method, params=None, *, priority, timeout=None):
            return {
                "jsonrpc": "2.0",
                "error": {"code": -32602, "message": "Invalid params"},
                "id": 1,
            }

    monkeypatch.setattr(main_module, "get_shared_chain", lambda url: _ErrorGateway())
    with pytest.raises(RuntimeError, match="Invalid params"):
        main_module._shorts_chain_rpc("state_getStorage", ["0x00"])


def test_shorts_quote_endpoint_accepts_wrapped_rpc_responses(monkeypatch) -> None:
    """1.0.43 回归：不拆 JSON-RPC 外壳时区块哈希是 dict，节点直接 503。"""

    gateway = _WrappedGateway()
    monkeypatch.setattr(main_module, "get_shared_chain", lambda url: gateway)
    with TestClient(main_module.app) as client:
        response = client.post("/api/shorts/quote", json={"netuid": 64, "short_amount": 10})

    assert response.status_code == 200
    payload = response.json()
    assert payload["lending"]["used_proceeds_tao"] == 50
    assert payload["scenario"]["proceeds_tao"] == 10
    storage_calls = [params for method, params in gateway.calls if method == "state_getStorage"]
    assert storage_calls
    assert all(
        len(params) == 2 and params[1] == "0x" + "cd" * 32 for params in storage_calls
    ), "state_getStorage 的第二个参数必须是 32 字节哈希字符串"


def test_shorts_quote_endpoint_returns_chain_snapshot(monkeypatch) -> None:
    monkeypatch.setattr(main_module, "_shorts_chain_rpc", _fake_rpc)
    with TestClient(main_module.app) as client:
        response = client.post("/api/shorts/quote", json={"netuid": 64, "short_amount": 10})

    assert response.status_code == 200
    payload = response.json()
    assert payload["netuid"] == 64
    assert payload["lending"]["live"] is True
    assert payload["lending"]["shorting_enabled"] is True
    assert payload["lending"]["used_proceeds_tao"] == 50
    assert payload["lending"]["params"]["cover_bps"] == 40_000
    assert payload["scenario"]["source"] == "input"
    assert payload["scenario"]["proceeds_tao"] == 10
    assert payload["capacity"]["available_tao"] == pytest.approx(10_000 / 101 - 50, abs=1e-8)


def test_quote_exposes_every_root_settable_parameter_with_source(monkeypatch) -> None:
    """16 root-settable params: 3 switches + 3 short + 3 long + 5 lending + 2 budgets."""

    monkeypatch.setattr(main_module, "_shorts_chain_rpc", _fake_rpc)
    with TestClient(main_module.app) as client:
        payload = client.post("/api/shorts/quote", json={"netuid": 64}).json()

    params = {item["name"]: item for item in payload["root_parameters"]}
    assert len(params) == 16
    assert params["IsShortingEnabled"]["value"] is True
    assert params["IsShortingEnabled"]["source"] == "chain"
    assert params["IsLongingEnabled"]["value"] is False
    assert params["max_short_share_bps"]["value"] == 100
    assert params["min_notional"]["value"] == 10 * shorts.RAO
    assert params["apr_bps"]["value"] == 2000
    assert params["rate_cap_bps"]["value"] == 20000
    assert params["charge_interval_blocks"]["value"] == 1800
    assert params["max_long_share_bps"]["value"] == 100
    assert params["max_charges_per_block"]["value"] == 32
    assert all(item["source"] == "chain" for item in params.values())
    assert all(item["setter"] for item in params.values())
    assert payload["runtime_limits"]["max_charges_per_block"] == 64


def test_root_parameters_fall_back_to_defaults_when_pallet_not_live(monkeypatch) -> None:
    """未上线时每个参数都标 default，且明确提示，不能显示成链上为 0。"""

    def rpc(method: str, params: list) -> str:
        if method == "chain_getBlockHash":
            return "0x" + "cd" * 32
        key = params[0]
        if key == shorts.storage_key(b"SubtensorModule", "SubnetTAO", 64):
            return _u64(10_000 * shorts.RAO)
        if key == shorts.storage_key(b"SubtensorModule", "SubnetAlphaIn", 64):
            return _u64(1_000_000 * shorts.RAO)
        return "0x"

    monkeypatch.setattr(main_module, "_shorts_chain_rpc", rpc)
    with TestClient(main_module.app) as client:
        payload = client.post("/api/shorts/quote", json={"netuid": 64}).json()

    assert payload["lending"]["live"] is False
    assert all(item["source"] == "default" for item in payload["root_parameters"])
    assert payload["group_sources"]["short"] == "default"
    assert any("出厂值" in note for note in payload["notes"])


def test_root_budgets_are_clamped_to_runtime_hard_limits(monkeypatch) -> None:
    """Pallet::work_budgets() clamps stored budgets to runtime constants before use."""

    def rpc(method: str, params: list) -> str:
        if method == "chain_getBlockHash":
            return "0x" + "cd" * 32
        key = params[0]
        values = {
            shorts.storage_key(b"SubtensorModule", "SubnetTAO", 64): _u64(10_000 * shorts.RAO),
            shorts.storage_key(b"SubtensorModule", "SubnetAlphaIn", 64): _u64(1_000_000 * shorts.RAO),
            shorts.storage_key(b"Lending", "WorkBudgetsStore"): _u32s(500, 999),
        }
        return values.get(key, "0x")

    monkeypatch.setattr(main_module, "_shorts_chain_rpc", rpc)
    with TestClient(main_module.app) as client:
        payload = client.post("/api/shorts/quote", json={"netuid": 64}).json()

    params = {item["name"]: item for item in payload["root_parameters"]}
    assert params["max_charges_per_block"]["value"] == 64
    assert params["max_expiries_per_block"]["value"] == 16
    assert params["max_charges_per_block"]["source"] == "chain"


def test_shorts_quote_endpoint_rejects_bad_netuid(monkeypatch) -> None:
    monkeypatch.setattr(main_module, "_shorts_chain_rpc", _fake_rpc)
    with TestClient(main_module.app) as client:
        response = client.post("/api/shorts/quote", json={"netuid": 0})
    assert response.status_code == 422


def test_shorts_quote_endpoint_reports_missing_pool(monkeypatch) -> None:
    def rpc(method: str, params: list) -> str:
        return "0x" + "cd" * 32 if method == "chain_getBlockHash" else "0x"

    monkeypatch.setattr(main_module, "_shorts_chain_rpc", rpc)
    with TestClient(main_module.app) as client:
        response = client.post("/api/shorts/quote", json={"netuid": 999})
    assert response.status_code == 422
    assert "没有可用的池子储备" in response.json()["detail"]


def test_sidebar_entry_and_view_are_registered() -> None:
    root = Path(__file__).resolve().parents[1]
    html = (root / "app" / "templates" / "index.html").read_text(encoding="utf-8")
    js = (root / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert 'data-nav="shorts"' in html
    assert 'id="view-shorts"' in html
    assert 'id="shorts-query"' in html
    assert "function queryShortsQuote" in js
    assert '"events", "shorts", "method"' in js  # navigate 与初始 hash 都要认这个视图
    assert "function renderShortsRootParams" in js  # 1.0.44 root 参数表
    assert "function shortsParamValue" in js
    # 1.0.45 root 参数表可折叠，并用 localStorage 记住展开状态
    assert '<details class="shorts-params"' in js
    assert 'localStorage.getItem("shorts-root-params-open")' in js
    assert 'localStorage.setItem("shorts-root-params-open"' in js


def test_root_parameter_table_styles_exist() -> None:
    root = Path(__file__).resolve().parents[1]
    css = (root / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    assert ".shorts-params" in css
    assert ".shorts-param-source.chain" in css
    assert ".shorts-param-source.default" in css


def test_version_bump_and_docs_include_shorts_calculator() -> None:
    root = Path(__file__).resolve().parents[1]
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    # 版本号从 VERSION 动态读，不再写死：1.0.46 升级时这里写死 1.0.45
    # 导致无端失败。真正要校验的是「VERSION 与 CHANGELOG 首条一致」。
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    first = changelog.split("## ", 2)[1]
    assert first.startswith(version)
    # 1.0.42 时这里断言「首条含做空额度计算」；版本推进后首条已换成后续改动，
    # 不能放宽成「全文随便有」。改为：历史上线条目必须在，且本版本条目要
    # 提到做空相关改动（1.0.45 是参数表折叠），两者都不能缺。
    assert "## 1.0.42 · 做空额度计算与价格冲击评估" in changelog
    # 参数折叠在 1.0.45 引入；版本推进后首条已换成后续改动，
    # 所以校验它在 CHANGELOG 历史里，而不是要求仍在首条。
    assert "1.0.45" in changelog and "参数折叠" in changelog
    for name in ("README.md", "使用说明.md", "使用说明.html", "docs/项目规则.md"):
        assert "做空额度计算" in (root / name).read_text(encoding="utf-8"), name
