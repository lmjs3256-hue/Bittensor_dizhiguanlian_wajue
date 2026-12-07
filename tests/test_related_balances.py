"""关联地址余额：批量 RPC、强关联优先/排除终点、含质押总额接口的回归测试。

1.0.47：旧实现逐地址 RPC（约 0.5s/次 + 2.5s 握手）在 12 秒预算内只能读到
少数地址，导致关联地址余额长期"未获取"。本文件锁定修复后的口径：
- collector 用 query_multi 批量查询（一次请求覆盖一批地址）
- 余额地址按「强关联优先 + 排除交易所/公共地址」挑选
- 含质押总余额接口只对可见页、逐地址、带缓存，失败回退不误判为 0
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

import app.collector as collector_module
import app.service as service_module
import app.taostats as taostats
from app.db import Database
from app.service import LinkService, _mask_address_for_message, _pick_balance_addresses
from app.taostats import AccountProfile


SEED = "5Gy8difKxYXC32zqk7kufGHpxsSBuGozbZ7Zo1iySsQCjEbt"


@pytest.fixture(autouse=True)
def reset_state():
    taostats.reset_client_state_for_tests()
    yield
    taostats.reset_client_state_for_tests()


def test_account_free_tao_decoding() -> None:
    """System.Account 解码：rao → TAO；空账户为 0；坏数据为 None。"""
    from decimal import Decimal

    assert collector_module._account_free_tao(
        {"data": {"free": 1_500_000_000, "reserved": 0}}
    ) == Decimal("1.5")
    assert collector_module._account_free_tao({"data": {"free": 0}}) == Decimal("0")
    assert collector_module._account_free_tao({"data": {"free": "bad"}}) is None


def test_query_account_balances_uses_query_multi(monkeypatch) -> None:
    """核心修复：批量 RPC 一次拿整批，不再逐地址发请求。"""
    import asyncio
    from decimal import Decimal

    addresses = [f"addr-{i}" for i in range(12)]
    multi_calls: list[int] = []
    single_calls: list[int] = []

    class FakeSubstrate:
        async def initialize(self):
            return None

        async def create_storage_key(self, module, storage, params):
            return SimpleNamespace(key=params[0])

        async def query_multi(self, keys):
            multi_calls.append(len(keys))
            # 真实 query_multi 返回 ScaleType，.value 才是解码后的 dict。
            return [
                (key, SimpleNamespace(value={"data": {"free": 2_000_000_000}}))
                for key in keys
            ]

        async def query(self, *args, **kwargs):
            single_calls.append(1)
            return {"value": {"data": {"free": 0}}}

        async def close(self):
            return None

    monkeypatch.setattr(collector_module, "AsyncSubstrateInterface", lambda _url: FakeSubstrate())

    result = asyncio.run(collector_module._query_account_balances("wss://fake", addresses))
    assert len(result) == 12
    assert all(value == Decimal("2") for value in result.values())
    assert multi_calls == [12]  # 一次批量请求
    assert single_calls == []  # 不再有逐地址请求


def test_pick_balance_addresses_strong_first_and_excludes_terminals() -> None:
    """强关联优先；交易所/公共地址不查余额；未获取也照常参与排序。"""
    rows = [
        SimpleNamespace(address="weak", strength="弱", total_tao=1000),
        SimpleNamespace(address="strong", strength="强", total_tao=50),
        SimpleNamespace(address="extreme", strength="极强", total_tao=10),
        SimpleNamespace(address="exchange", strength="极强", total_tao=9999),
        SimpleNamespace(address="public", strength="强", total_tao=9999),
    ]
    picked, excluded = _pick_balance_addresses(
        rows, excluded_roles={"exchange", "public"}
    )
    assert picked == ["extreme", "strong", "weak"]
    assert excluded == 2


def test_pick_balance_addresses_respects_limit() -> None:
    """超过上限时保留 strongest 的前 N 个。"""
    rows = [
        SimpleNamespace(address=f"a{i}", strength="强" if i < 2 else "弱", total_tao=i)
        for i in range(6)
    ]
    picked, _ = _pick_balance_addresses(rows, excluded_roles=set(), limit=3)
    # 先按强度档（a0/a1 为强，其余为弱），同档按累计金额降序：
    # a1(total=1) > a0(total=0)，再取弱档金额最大的 a5(total=5)。
    assert picked == ["a1", "a0", "a5"]


def test_related_balance_totals_uses_profile_and_masks_errors(monkeypatch) -> None:
    """含质押总额走账户画像；失败的地址返回 null，提示里只出现掩码地址。"""
    calls: list[str] = []

    good = "5FEnVtFKtZMe1LRvWZLmzT1YHwYkJZfT5bYyAc4cYJZQ8xj9"
    bad = "5DceuTr7XPqw67PNHW9ewzzo2cZ7Cm8HgfjwUqEpd8Mh8QNg"

    def fake_profile(address):
        calls.append(address)
        if address == good:
            return AccountProfile(
                balance_total_tao="123.45", balance_free_tao="1", from_cache=False
            )
        from app.taostats import TaostatsUnavailableError

        raise TaostatsUnavailableError("节点超时")

    monkeypatch.setattr(service_module, "get_account_profile", fake_profile)
    monkeypatch.setattr(service_module, "is_valid_ss58", lambda _a: True)

    with TemporaryDirectory() as directory:
        database = Database(Path(directory) / "balance-total.db")
        try:
            database.initialize()
            service = LinkService(database, "wss://fake")
            result = service.related_balance_totals([good, bad])
            assert result["balances"][good] == "123.45"
            assert result["balances"][bad] is None
            assert result["api_requests"] == 1
            # 失败提示里不得出现完整地址，只能头 4 + 尾 4。
            warnings_text = " ".join(result["warnings"])
            assert bad not in warnings_text
            assert "5Dce" in warnings_text and "8QNg" in warnings_text
            assert any("未取得" in w for w in result["warnings"])
        finally:
            database.engine.dispose()


def test_related_balance_totals_caps_addresses(monkeypatch) -> None:
    """含质押接口限制一次查询的地址数，防止烧额度。"""
    seen: list[str] = []
    monkeypatch.setattr(
        service_module, "get_account_profile",
        lambda address: (seen.append(address) or AccountProfile(balance_total_tao="1")),
    )
    monkeypatch.setattr(service_module, "is_valid_ss58", lambda _a: True)
    with TemporaryDirectory() as directory:
        database = Database(Path(directory) / "balance-cap.db")
        try:
            database.initialize()
            service = LinkService(database, "wss://fake")
            result = service.related_balance_totals([f"addr{i}" for i in range(20)], max_addresses=5)
            assert len(seen) == 5
            assert result["limited"] is True
        finally:
            database.engine.dispose()


def test_mask_address_for_message() -> None:
    """提示语里的地址必须是头 4 + 尾 4。"""
    assert _mask_address_for_message("5FEnVtFKtZMe1LRvWZLmzT1YHwYkJZfT5bYyAc4cYJZQ8xj9") == "5FEn…8xj9"


def test_frontend_has_balance_sort_filter_and_create_threshold() -> None:
    """前端静态断言：余额排序/过滤/建库阈值控件与接口调用都在。"""
    root = Path(__file__).resolve().parents[1]
    js = (root / "app" / "static" / "app.js").read_text(encoding="utf-8")
    html = (root / "app" / "templates" / "index.html").read_text(encoding="utf-8")
    css = (root / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    assert "data-sort-balance" in js
    assert "sortByBalance" in js and "rowPassesBalanceFilter" in js
    assert "/api/relations/balances" in js
    assert "balanceValueOf" in js
    assert 'id="related-balance-min"' in html
    assert 'id="import-balance-min"' in html
    assert ".balance-sort" in css and ".balance-cell" in css


def test_main_exposes_balances_route() -> None:
    """新接口必须注册。"""
    from app.main import app

    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/relations/balances" in paths
