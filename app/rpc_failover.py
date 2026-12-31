"""主网 RPC 候选节点池、健康检查与故障自动切换（1.0.50）。

设计口径见 ``docs/项目规则.md`` 第 54 条：

- 官方三节点按顺序兜底：Finney 主入口 → 主网 Archive → 主网 Lite；
  另可在设置页添加自定义 ws/wss 节点。
- 故障切备用、不自动回切，避免主节点抖动导致来回切换；手动可切回默认。
- 切换决策集中在本模块，真正断开/重建共享连接由 ``main.py`` 注册的
  ``on_switch`` 回调执行，保证全链路始终只共用一条 ``SharedChainGateway``
  （规则 13），不为切换另开第二条主链连接。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse, urlunparse

from . import settings_store

DEFAULT_RPC_URL = "wss://entrypoint-finney.opentensor.ai:443"

#: 官方公开主网节点（来源见 docs/项目规则.md 第 54 条）。
#: Lite 节点仅保留近期状态，历史查询受限，因此排在 Archive 之后。
OFFICIAL_RPC_ENDPOINTS: tuple[dict[str, str], ...] = (
    {"url": DEFAULT_RPC_URL, "label": "Finney 主入口", "kind": "official"},
    {"url": "wss://archive.chain.opentensor.ai:443", "label": "主网 Archive", "kind": "official"},
    {"url": "wss://lite.chain.opentensor.ai:443", "label": "主网 Lite", "kind": "official"},
)

#: 本地索引游标的逻辑键：切换节点后仍沿用同一条游标，避免按 URL 分裂重扫历史。
CHAIN_CURSOR_KEY = "finney:mainnet"

DEFAULT_FAIL_THRESHOLD = 2
DEFAULT_COOLDOWN_SECONDS = 60.0
FAILED_NODE_COOLDOWN_SECONDS = 120.0
PROBE_TIMEOUT_SECONDS = 6.0
STATUS_CACHE_SECONDS = 20.0
MAX_CUSTOM_ENDPOINTS = 8

#: HTTP JSON-RPC 统一直连：链库的 WebSocket 客户端走裸 socket（不读 HTTP_PROXY/
#: HTTPS_PROXY），而 urllib/httpx 默认会读环境变量里的本机代理。V2Ray 重启后
#: 代理端口会变，走代理的探测与 HTTP 辅助查询就会出现 SSL EOF / 超时，明明
#: WebSocket 主链路好好的。这里强制不走环境变量代理，和 WebSocket 保持同一路径。
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def open_direct(request: urllib.request.Request, *, timeout: float) -> Any:
    """用直连 opener 发 HTTP 请求（禁用环境变量代理）。"""

    return _DIRECT_OPENER.open(request, timeout=timeout)


def normalize_rpc_url(url: str) -> str:
    """校验并规范化 RPC 地址，只接受 ws/wss/http/https。"""

    value = str(url or "").strip()
    parsed = urlparse(value)
    if parsed.scheme not in {"ws", "wss", "http", "https"} or not parsed.netloc:
        raise ValueError("RPC 地址必须以 ws://、wss://、http:// 或 https:// 开头，且包含主机名")
    return value.rstrip("/")


def http_rpc_url(url: str) -> str:
    """把 ws/wss 地址转成对应的 HTTP JSON-RPC 地址。"""

    parsed = urlparse(normalize_rpc_url(url))
    scheme = {"ws": "http", "wss": "https"}.get(parsed.scheme, parsed.scheme)
    return urlunparse(parsed._replace(scheme=scheme))


def probe_rpc_url(url: str, *, timeout: float = PROBE_TIMEOUT_SECONDS) -> dict[str, Any]:
    """用一次轻量 ``chain_getHeader`` 判断节点是否可用，并返回当前高度。

    探测走 HTTP JSON-RPC，不建立 WebSocket 订阅，因此不会与主链共享连接抢带宽。
    任何网络、超时、HTTP 状态或 JSON-RPC 错误都收敛为 ``ok=False`` 的字典。
    """

    checked_at = time.time()
    payload = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "chain_getHeader", "params": []}
    ).encode("utf-8")
    request = urllib.request.Request(
        http_rpc_url(url),
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "bittensor-wallet-link-intel/1.0"},
    )
    try:
        with open_direct(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("RPC 响应不是 JSON 对象")
        if data.get("error"):
            message = data["error"]
            detail = message.get("message") if isinstance(message, dict) else str(message)
            raise RuntimeError(str(detail or "JSON-RPC error"))
        result = data.get("result")
        if not isinstance(result, dict) or "number" not in result:
            raise ValueError("chain_getHeader 未返回区块高度")
        height = int(str(result["number"]), 16)
        return {"ok": True, "url": url, "height": height, "error": "", "checked_at": checked_at}
    except Exception as exc:  # noqa: BLE001 - 探测失败要变成可读状态
        return {
            "ok": False,
            "url": url,
            "height": None,
            "error": f"{type(exc).__name__}: {exc}" or type(exc).__name__,
            "checked_at": checked_at,
        }


class RpcFailoverManager:
    """管理候选节点顺序、失败计数与切换持久化。"""

    def __init__(
        self,
        initial_url: str | None = None,
        *,
        on_switch: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._on_switch = on_switch
        saved = settings_store.load_rpc_failover()

        self.enabled = bool(saved.get("enabled", True))
        self.fail_threshold = max(1, min(int(saved.get("fail_threshold", DEFAULT_FAIL_THRESHOLD) or 1), 10))
        self.cooldown_seconds = max(5.0, float(saved.get("cooldown_seconds", DEFAULT_COOLDOWN_SECONDS) or DEFAULT_COOLDOWN_SECONDS))
        self.custom_urls: list[str] = [
            u for u in self._clean_custom_list(saved.get("custom_urls"))
        ]

        # 1.0.51：上次保存的当前节点（无论手动切换还是故障切换）优先于默认配置，
        # 重启服务后保持用户手动选定的节点；只有保存值失效时才回退到配置默认值。
        saved_active = str(saved.get("active_url") or "").strip()
        saved_candidate = ""
        if saved_active:
            try:
                saved_candidate = normalize_rpc_url(saved_active)
            except ValueError:
                saved_candidate = ""
        if saved_candidate and self.is_candidate(saved_candidate):
            self._active_url = saved_candidate
        elif initial_url:
            normalized_initial = normalize_rpc_url(initial_url)
            if (
                normalized_initial not in {item["url"] for item in OFFICIAL_RPC_ENDPOINTS}
                and normalized_initial not in self.custom_urls
                and len(self.custom_urls) < MAX_CUSTOM_ENDPOINTS
            ):
                self.custom_urls.append(normalized_initial)
            self._active_url = normalized_initial
        else:
            self._active_url = DEFAULT_RPC_URL

        self._consecutive_failures = 0
        self._cooldown_until = 0.0
        self._node_cooldowns: dict[str, float] = {}
        self._probe_cache: dict[str, dict[str, Any]] = {}
        self._last_error = ""
        self._last_switch_error = ""
        self._last_switch_at: str | None = saved.get("last_switch_at")

    @staticmethod
    def _clean_custom_list(raw: Any) -> list[str]:
        if not isinstance(raw, list):
            return []
        official = {item["url"] for item in OFFICIAL_RPC_ENDPOINTS}
        output: list[str] = []
        for item in raw:
            try:
                url = normalize_rpc_url(str(item))
            except ValueError:
                continue
            if url in official or url in output:
                continue
            output.append(url)
            if len(output) >= MAX_CUSTOM_ENDPOINTS:
                break
        return output

    def _persist(self) -> None:
        settings_store.save_rpc_failover(
            {
                "enabled": self.enabled,
                "active_url": self._active_url,
                "custom_urls": list(self.custom_urls),
                "fail_threshold": self.fail_threshold,
                "cooldown_seconds": self.cooldown_seconds,
                "last_switch_at": self._last_switch_at,
            }
        )

    @property
    def active_url(self) -> str:
        with self._lock:
            return self._active_url

    def candidates(self) -> list[dict[str, str]]:
        with self._lock:
            items = [dict(item) for item in OFFICIAL_RPC_ENDPOINTS]
            for url in self.custom_urls:
                items.append({"url": url, "label": "自定义节点", "kind": "custom"})
            return items

    def candidate_urls(self) -> list[str]:
        return [item["url"] for item in self.candidates()]

    def is_candidate(self, url: str) -> bool:
        try:
            normalized = normalize_rpc_url(url)
        except ValueError:
            return False
        return normalized in self.candidate_urls()

    def endpoint_info(self, url: str) -> dict[str, str]:
        for item in self.candidates():
            if item["url"] == url:
                return item
        return {"url": url, "label": "未知节点", "kind": "custom"}

    def set_on_switch(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        with self._lock:
            self._on_switch = callback

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self.enabled = bool(enabled)
            self._consecutive_failures = 0
            self._persist()
            return self.status()

    def add_custom_url(self, url: str) -> dict[str, Any]:
        normalized = normalize_rpc_url(url)
        with self._lock:
            if normalized in {item["url"] for item in OFFICIAL_RPC_ENDPOINTS}:
                raise ValueError("该地址已是内置官方节点")
            if normalized not in self.custom_urls:
                if len(self.custom_urls) >= MAX_CUSTOM_ENDPOINTS:
                    raise ValueError(f"自定义节点最多 {MAX_CUSTOM_ENDPOINTS} 个")
                self.custom_urls.append(normalized)
                self._persist()
            return self.status()

    def remove_custom_url(self, url: str) -> dict[str, Any]:
        normalized = normalize_rpc_url(url)
        with self._lock:
            if normalized in self.custom_urls:
                self.custom_urls.remove(normalized)
                self._persist()
            return self.status()

    def record_success(self, url: str) -> None:
        with self._lock:
            if normalize_rpc_url(url) != self._active_url:
                return
            self._consecutive_failures = 0
            self._last_error = ""
            self._probe_cache[url] = {
                "ok": True,
                "url": url,
                "height": (self._probe_cache.get(url) or {}).get("height"),
                "error": "",
                "checked_at": time.time(),
            }

    def record_failure(self, url: str, reason: str = "") -> dict[str, Any] | None:
        """累计当前节点连接故障；达到阈值后自动切到下一个可用候选。

        只处理连接/传输类错误：调用方应确保业务错误（如 UnknownBlock）不传入。
        """

        with self._lock:
            if not self.enabled:
                return None
            try:
                normalized = normalize_rpc_url(url)
            except ValueError:
                return None
            if normalized != self._active_url:
                return None
            self._consecutive_failures += 1
            self._last_error = str(reason or "")[:240]
            self._probe_cache[normalized] = {
                "ok": False,
                "url": normalized,
                "height": None,
                "error": self._last_error,
                "checked_at": time.time(),
            }
            if self._consecutive_failures < self.fail_threshold:
                return None
            if time.time() < self._cooldown_until:
                return None
            next_url = self._choose_next_locked()
            if next_url is None:
                return None
            return self._switch_locked(
                next_url,
                reason=self._last_error or "主网 RPC 连接异常",
                manual=False,
                probe=True,
            )

    def _choose_next_locked(self) -> str | None:
        urls = self.candidate_urls()
        if not urls or self._active_url not in urls:
            return None
        start = urls.index(self._active_url)
        now = time.time()
        ordered = urls[start + 1:] + urls[:start]
        cool = [u for u in ordered if now < self._node_cooldowns.get(u, 0.0)]
        fresh = [u for u in ordered if u not in cool]
        return (fresh or cool or [None])[0]

    def _switch_locked(
        self,
        url: str,
        *,
        reason: str,
        manual: bool,
        probe: bool,
    ) -> dict[str, Any] | None:
        normalized = normalize_rpc_url(url)
        if normalized not in self.candidate_urls():
            raise ValueError(f"节点不在候选列表中：{normalized}")
        previous = self._active_url
        if normalized == previous:
            return {"changed": False, "from": previous, "to": normalized, "reason": reason}

        probe_result = probe_rpc_url(normalized) if probe else None
        if probe_result and not probe_result["ok"]:
            raise RuntimeError(f"节点 {normalized} 当前不可达：{probe_result['error']}")

        now = time.time()
        self._node_cooldowns[previous] = now + FAILED_NODE_COOLDOWN_SECONDS
        self._cooldown_until = now + self.cooldown_seconds
        self._active_url = normalized
        self._consecutive_failures = 0
        self._last_error = ""
        self._last_switch_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        self._probe_cache[normalized] = probe_result or {
            "ok": True,
            "url": normalized,
            "height": None,
            "error": "",
            "checked_at": now,
        }
        self._persist()

        decision = {
            "changed": True,
            "from": previous,
            "to": normalized,
            "from_label": self.endpoint_info(previous)["label"],
            "to_label": self.endpoint_info(normalized)["label"],
            "reason": str(reason or "")[:240],
            "manual": bool(manual),
            "auto": not bool(manual),
            "height": (probe_result or {}).get("height"),
            "at": self._last_switch_at,
        }
        callback = self._on_switch
        if callback is not None:
            try:
                callback(decision)
            except Exception as exc:  # noqa: BLE001 - 切换已落盘，回调失败不能回滚
                self._last_switch_error = f"{type(exc).__name__}: {exc}"
                decision["callback_error"] = self._last_switch_error
        return decision

    def switch_to(
        self,
        url: str,
        *,
        reason: str = "手动切换节点",
        probe: bool = True,
    ) -> dict[str, Any] | None:
        with self._lock:
            return self._switch_locked(url, reason=reason, manual=True, probe=probe)

    def reset_default(self) -> dict[str, Any] | None:
        return self.switch_to(DEFAULT_RPC_URL, reason="恢复默认主入口节点")

    def check_health(self, *, force: bool = False) -> dict[str, Any]:
        """后台巡检当前节点；连续失败达到阈值时触发自动切换。"""

        with self._lock:
            url = self._active_url
            cached = self._probe_cache.get(url)
            if not force and cached and (time.time() - cached["checked_at"]) < STATUS_CACHE_SECONDS:
                result = cached
            else:
                result = probe_rpc_url(url)
                self._probe_cache[url] = result
        if result["ok"]:
            self.record_success(url)
            return result
        return {**result, "switch": self.record_failure(url, result["error"])}

    def status(self, *, probe_all: bool = False) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            targets = [
                item["url"] for item in self.candidates()
                if probe_all
                or (self._probe_cache.get(item["url"]) or {}).get("checked_at", 0.0) + STATUS_CACHE_SECONDS <= now
            ]
            if len(targets) > 1:
                # 多个候选并行探测，避免设置页串行等待 3 × 6 秒。
                from concurrent.futures import ThreadPoolExecutor

                with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
                    for url, result in zip(targets, pool.map(probe_rpc_url, targets)):
                        self._probe_cache[url] = result
            elif len(targets) == 1:
                self._probe_cache[targets[0]] = probe_rpc_url(targets[0])

            endpoints: list[dict[str, Any]] = []
            for info in self.candidates():
                url = info["url"]
                cached = self._probe_cache.get(url) or probe_rpc_url(url)
                endpoints.append(
                    {
                        **info,
                        "active": url == self._active_url,
                        "reachable": bool(cached["ok"]),
                        "height": cached.get("height"),
                        "error": cached.get("error", ""),
                        "custom": info["kind"] == "custom",
                    }
                )
            active_info = self.endpoint_info(self._active_url)
            return {
                "enabled": self.enabled,
                "active_url": self._active_url,
                "active_label": active_info["label"],
                "fail_threshold": self.fail_threshold,
                "cooldown_seconds": self.cooldown_seconds,
                "consecutive_failures": self._consecutive_failures,
                "last_error": self._last_error,
                "last_switch_error": self._last_switch_error,
                "last_switch_at": self._last_switch_at,
                "custom_urls": list(self.custom_urls),
                "endpoints": endpoints,
                "message": (
                    f"当前使用 {active_info['label']}；节点连续失败 {self.fail_threshold} 次后自动切到下一个可用候选，"
                    "恢复后不自动回切。可在下方手动选择节点，手动选择会保存并在重启后保持。"
                    if self.enabled
                    else "自动切换已关闭，当前节点固定为上方所选节点；可在下方手动切换，选择会保存并在重启后保持。"
                ),
            }


_manager: RpcFailoverManager | None = None
_manager_lock = threading.Lock()


def configure_failover_manager(
    initial_url: str | None = None,
    *,
    on_switch: Callable[[dict[str, Any]], None] | None = None,
) -> RpcFailoverManager:
    """在服务启动时建立（或重置）全局故障切换管理器。"""

    global _manager
    with _manager_lock:
        if _manager is not None:
            _manager.set_on_switch(on_switch)
        else:
            _manager = RpcFailoverManager(initial_url, on_switch=on_switch)
        return _manager


def get_failover_manager() -> RpcFailoverManager:
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = RpcFailoverManager()
        return _manager


def active_rpc_url() -> str:
    return get_failover_manager().active_url
