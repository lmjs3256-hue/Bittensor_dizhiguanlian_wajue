from __future__ import annotations

import asyncio
import threading

import pytest

import app.collector as collector_module
import app.event_monitor.substrate_adapter as adapter_module
from app.collector import RPCCollector
from app.event_monitor.substrate_adapter import AsyncSubstrateAdapter
from app.shared_chain import (
    PRIORITY_EVENT,
    PRIORITY_NORMAL,
    SharedChainGateway,
    SharedChainResetError,
    configure_shared_chain,
    shutdown_shared_chain,
)


class FakeClient:
    def __init__(self):
        self.init_count = 0

    async def initialize(self):
        self.init_count += 1

    async def close(self):
        return None


def test_event_priority_jumps_ahead_of_queued_address_scan():
    order: list[str] = []
    started = threading.Event()
    client = FakeClient()

    async def operation(name: str, delay: float = 0):
        order.append(name)
        if name == "normal-1":
            started.set()
        if delay:
            await asyncio.sleep(delay)

    gateway = SharedChainGateway("fake://chain", client_factory=lambda: client)
    try:
        first = gateway.submit(PRIORITY_NORMAL, lambda _: operation("normal-1", 0.15))
        assert started.wait(timeout=2)
        second = gateway.submit(PRIORITY_NORMAL, lambda _: operation("normal-2"))
        event = gateway.submit(PRIORITY_EVENT, lambda _: operation("event"))
        event.result(timeout=5)
        second.result(timeout=5)
        first.result(timeout=5)
        assert order == ["normal-1", "event", "normal-2"]
        assert client.init_count == 1
        stats = gateway.stats()
        assert stats["event"] == 1
        assert stats["normal"] == 2
    finally:
        gateway.close()


class FakeCollectorGateway:
    def __init__(self):
        self.calls: list[tuple[str, int]] = []

    async def initialize(self, *, priority):
        self.calls.append(("initialize", priority))

    async def init_runtime(self, *, priority):
        self.calls.append(("init_runtime", priority))

    async def get_block_number(self, *, priority):
        self.calls.append(("head", priority))
        return 10

    async def get_block_with_events(self, block_number, *, priority):
        self.calls.append(("bundle", priority))
        block = {"header": {"hash": "0x" + "a" * 64}, "extrinsics": []}
        return block, [], "0x" + "a" * 64


def test_address_auto_import_uses_normal_priority_shared_gateway(monkeypatch):
    gateway = FakeCollectorGateway()
    monkeypatch.setattr(collector_module, "get_shared_chain", lambda url: gateway)
    batches = []

    async def on_batch(rows, block_number, block_hash):
        batches.append((rows, block_number, block_hash))

    result = asyncio.run(
        RPCCollector("fake://chain").collect_range(start=10, end=10, on_batch=on_batch)
    )
    assert result["scanned_blocks"] == 1
    assert result["head_block"] == 10
    assert batches and batches[0][1] == 10
    assert gateway.calls == [
        ("initialize", PRIORITY_NORMAL),
        ("init_runtime", PRIORITY_NORMAL),
        ("head", PRIORITY_NORMAL),
        ("bundle", PRIORITY_NORMAL),
    ]


class PriorityRecorder:
    def __init__(self):
        self.calls = []

    def rpc_request_sync(self, method, params, *, priority):
        self.calls.append((method, priority))
        return {"result": "0x1"}


def test_event_adapter_uses_shared_gateway_event_priority(monkeypatch):
    gateway = PriorityRecorder()
    monkeypatch.setattr(adapter_module, "get_shared_chain", lambda url: gateway)
    adapter = AsyncSubstrateAdapter("fake://chain")
    assert adapter.rpc_request("chain_getHeader", []) == {"result": "0x1"}
    assert gateway.calls == [("chain_getHeader", PRIORITY_EVENT)]
    adapter.close()


def test_event_timeout_resets_gateway_and_allows_reconnect():
    started = threading.Event()

    class Client:
        init_count = 0

        async def initialize(self):
            type(self).init_count += 1

        async def close(self):
            return None

    async def hang(_client):
        started.set()
        await asyncio.Event().wait()

    gateway = SharedChainGateway("fake://chain", client_factory=Client)
    try:
        with pytest.raises(TimeoutError, match="timed out"):
            gateway.run_sync(PRIORITY_EVENT, hang, timeout=0.08)
        assert started.is_set()
        stats = gateway.stats()
        assert stats["timeouts"] == 1
        assert stats["resets"] == 1
        assert gateway.run_sync(PRIORITY_EVENT, lambda _client: 7, timeout=2) == 7
        assert Client.init_count >= 2
    finally:
        gateway.close()


def test_manual_reset_releases_pending_event_future():
    started = threading.Event()

    class Client:
        async def initialize(self):
            return None

        async def close(self):
            return None

    async def hang(_client):
        started.set()
        await asyncio.Event().wait()

    gateway = SharedChainGateway("fake://chain", client_factory=Client)
    try:
        pending = gateway.submit(PRIORITY_EVENT, hang)
        assert started.wait(timeout=2)
        stats = gateway.reset(reason="test reset", timeout=3)
        assert stats["resets"] == 1
        with pytest.raises(RuntimeError, match="shared chain"):
            pending.result(timeout=2)
        assert gateway.run_sync(PRIORITY_EVENT, lambda _client: "ok", timeout=2) == "ok"
    finally:
        gateway.close()


def test_background_timeout_resets_connection_without_counting_rpc_failure():
    """1.0.52：后台索引扫描超时只释放连接，不算节点故障；事件超时也只报一次。"""

    import time as _time

    failures: list[tuple[str, str]] = []
    started = threading.Event()

    class Client:
        async def initialize(self):
            return None

        async def close(self):
            return None

    async def hang(_client):
        started.set()
        await asyncio.Event().wait()

    gateway = SharedChainGateway(
        "fake://chain",
        client_factory=Client,
        on_failure=lambda url, reason: failures.append((url, reason)),
    )
    try:
        with pytest.raises(TimeoutError, match="timed out"):
            gateway.run_sync(PRIORITY_NORMAL, hang, timeout=0.08)
        assert started.wait(timeout=2)
        _time.sleep(0.2)
        assert failures == []
        assert gateway.stats()["resets"] == 1

        with pytest.raises(TimeoutError, match="timed out"):
            gateway.run_sync(PRIORITY_EVENT, hang, timeout=0.08)
        deadline = _time.time() + 2
        while not failures and _time.time() < deadline:
            _time.sleep(0.02)
        assert len(failures) == 1
        assert "timeout" in failures[0][1]
    finally:
        gateway.close()


def test_gateway_reset_error_is_internal_not_transport():
    from app.shared_chain import is_transport_error

    assert issubclass(SharedChainResetError, RuntimeError)
    assert is_transport_error(SharedChainResetError("shared chain reset: operation timeout after 120s")) is False
