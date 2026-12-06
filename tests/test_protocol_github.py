"""Bittensor 主网 GitHub 动态监控回归测试（1.0.45）。

覆盖：全网级事件口径、正式/候选 Release 分类、候选转正式、
重要 commit 过滤、基线不推送、限流隔离、模拟信号占位符。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.event_monitor.github import (
    GitHubCollector,
    GitHubError,
    GitHubRateLimitError,
    PROTOCOL_EVENTS,
    PROTOCOL_REPOSITORIES,
    PROTOCOL_STATE_COLLECTOR,
    is_important_protocol_commit,
)
from app.event_monitor.server import _signal_summary
from app.event_monitor.storage import Store


def _release(release_id: str, tag: str, *, prerelease: bool = False) -> dict:
    return {
        "id": release_id,
        "tag_name": tag,
        "name": f"Runtime {tag.lstrip('v')}"
        + (" (proposed)" if prerelease else ""),
        "prerelease": prerelease,
        "draft": False,
        "html_url": f"https://github.com/RaoFoundation/subtensor/releases/tag/{tag}",
        "published_at": "2026-12-06T00:00:00Z",
    }


def _commit(sha: str, message: str) -> dict:
    return {
        "sha": sha,
        "html_url": f"https://github.com/RaoFoundation/subtensor/commit/{sha}",
        "commit": {"message": message, "author": {"date": "2026-12-06T00:00:00Z"}},
    }


class ProtocolScriptClient:
    """按仓库返回脚本化的 releases/commits，避免真实 API。"""

    token = "test-token"

    def __init__(self, script: dict[str, tuple[list, list]]):
        self.script = script
        self.calls: list[str] = []

    def get(self, path: str):
        self.calls.append(path)
        for key, (releases, commits) in self.script.items():
            if f"/repos/{key}/" in path:
                if "/releases" in path:
                    return releases
                if "/commits" in path:
                    return commits
        return []


def _collector(store: Store, client, published=None):
    seen: list[dict] = []
    return GitHubCollector(
        store=store,
        publish=lambda event, kind: seen.append(event),
        status=lambda *args: None,
        client=client,
        interval_seconds=300,
    ), seen


class MainnetGithubTests(unittest.TestCase):
    def test_protocol_repositories_are_official_only(self) -> None:
        self.assertEqual(PROTOCOL_REPOSITORIES[0], ("RaoFoundation", "subtensor"))
        self.assertIn(("RaoFoundation", "btcli"), PROTOCOL_REPOSITORIES)
        self.assertNotIn(("opentensor", "subtensor"), PROTOCOL_REPOSITORIES)

    def test_important_commit_filter(self) -> None:
        for message in ("bump spec_version to 500", "fix security issue",
                        "Release v498", "emergency hotfix", "upgrade runtime"):
            self.assertTrue(is_important_protocol_commit(message), message)
        for message in ("Update Cargo.lock", "docs: fix typo", "Merge PR #1234"):
            self.assertFalse(is_important_protocol_commit(message), message)

    def test_first_poll_only_builds_baseline_and_publishes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            client = ProtocolScriptClient({
                "RaoFoundation/subtensor": ([_release("1", "v498")], [_commit("a", "Release v498")]),
            })
            collector, seen = _collector(store, client)
            result = collector.poll_protocol_github()
            self.assertEqual(result["events_created"], 0)
            self.assertEqual(seen, [])
            state = store.get_cursor(PROTOCOL_STATE_COLLECTOR)
            self.assertIsNotNone(state)
            self.assertEqual(
                state["RaoFoundation/subtensor"]["release_cursor"], "1"
            )

    def test_formal_release_becomes_network_wide_event(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            key = "RaoFoundation/subtensor"
            # 先建基线（v497），再轮到 v498 正式发布
            base = ProtocolScriptClient({key: ([_release("1", "v497")], [_commit("a", "init")])})
            collector, _ = _collector(store, base)
            collector.poll_protocol_github()
            store.set_collector_state(
                PROTOCOL_STATE_COLLECTOR,
                {**store.get_cursor(PROTOCOL_STATE_COLLECTOR), "last_poll_at": 0},
            )

            client = ProtocolScriptClient({
                key: ([_release("2", "v498"), _release("1", "v497")], [_commit("a", "init")]),
            })
            collector, seen = _collector(store, client)
            result = collector.poll_protocol_github()
            self.assertEqual(result["releases"], 1)
            self.assertEqual(result["candidates"], 0)
            self.assertEqual(len(seen), 1)
            event = seen[0]
            self.assertEqual(event["event_name"], PROTOCOL_EVENTS["release"][1])
            self.assertEqual(event["netuid"], 0)
            self.assertTrue(event["summary"].startswith("全网"))
            self.assertTrue(event["details"]["network_wide"])
            self.assertIn("v498", event["summary"])

    def test_candidate_release_not_reported_as_official(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            key = "RaoFoundation/subtensor"
            base = ProtocolScriptClient({key: ([_release("1", "v498")], [_commit("a", "init")])})
            collector, _ = _collector(store, base)
            collector.poll_protocol_github()
            store.set_collector_state(
                PROTOCOL_STATE_COLLECTOR,
                {**store.get_cursor(PROTOCOL_STATE_COLLECTOR), "last_poll_at": 0},
            )

            candidate = _release("2", "v499", prerelease=True)
            client = ProtocolScriptClient({
                key: ([candidate, _release("1", "v498")], [_commit("a", "init")]),
            })
            collector, seen = _collector(store, client)
            result = collector.poll_protocol_github()
            self.assertEqual(result["candidates"], 1)
            self.assertEqual(result["releases"], 0)
            event = seen[0]
            self.assertEqual(event["event_name"], PROTOCOL_EVENTS["candidate"][1])
            self.assertIn("尚未正式上线", event["summary"])
            self.assertTrue(event["details"]["candidate"])

    def test_candidate_promoted_to_formal_pushes_second_event(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            key = "RaoFoundation/subtensor"
            candidate = _release("2", "v499", prerelease=True)
            base = ProtocolScriptClient({key: ([candidate, _release("1", "v498")], [_commit("a", "init")])})
            collector, _ = _collector(store, base)
            collector.poll_protocol_github()
            store.set_collector_state(
                PROTOCOL_STATE_COLLECTOR,
                {**store.get_cursor(PROTOCOL_STATE_COLLECTOR), "last_poll_at": 0},
            )

            promoted = _release("2", "v499", prerelease=False)
            client = ProtocolScriptClient({
                key: ([promoted, _release("1", "v498")], [_commit("a", "init")]),
            })
            collector, seen = _collector(store, client)
            result = collector.poll_protocol_github()
            self.assertEqual(result["releases"], 1)
            self.assertEqual(len(seen), 1)
            event = seen[0]
            self.assertEqual(event["event_name"], PROTOCOL_EVENTS["release"][1])
            self.assertEqual(event["event_id"],
                             __import__("hashlib").sha256(
                                 f"github:protocol:{key}:release:2:release".encode()
                             ).hexdigest())

    def test_candidate_state_survives_idle_poll_then_promotes(self) -> None:
        """候选连续几轮未转正时不能丢失候选状态，否则之后转正检测不到。"""
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            key = "RaoFoundation/subtensor"
            candidate = _release("2", "v499", prerelease=True)
            base = ProtocolScriptClient({key: ([candidate, _release("1", "v498")], [_commit("a", "init")])})
            collector, _ = _collector(store, base)
            collector.poll_protocol_github()

            # 中间一轮：候选仍在、游标不变，不应丢状态也不应重复推送
            store.set_collector_state(
                PROTOCOL_STATE_COLLECTOR,
                {**store.get_cursor(PROTOCOL_STATE_COLLECTOR), "last_poll_at": 0},
            )
            idle, idle_seen = _collector(store, ProtocolScriptClient({
                key: ([candidate, _release("1", "v498")], [_commit("a", "init")]),
            }))
            idle.poll_protocol_github()
            self.assertEqual(idle_seen, [])
            state = store.get_cursor(PROTOCOL_STATE_COLLECTOR)
            self.assertIn("2", state[key]["candidate_ids"])

            # 再一轮：候选转正，应推正式上线
            store.set_collector_state(
                PROTOCOL_STATE_COLLECTOR,
                {**state, "last_poll_at": 0},
            )
            promoted = _release("2", "v499", prerelease=False)
            final, final_seen = _collector(store, ProtocolScriptClient({
                key: ([promoted, _release("1", "v498")], [_commit("a", "init")]),
            }))
            result = final.poll_protocol_github()
            self.assertEqual(result["releases"], 1)
            self.assertEqual(len(final_seen), 1)
            self.assertEqual(final_seen[0]["event_name"], PROTOCOL_EVENTS["release"][1])

    def test_important_commit_only(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            key = "RaoFoundation/subtensor"
            base = ProtocolScriptClient({
                key: ([_release("1", "v498")], [_commit("c0", "init")]),
            })
            collector, _ = _collector(store, base)
            collector.poll_protocol_github()
            store.set_collector_state(
                PROTOCOL_STATE_COLLECTOR,
                {**store.get_cursor(PROTOCOL_STATE_COLLECTOR), "last_poll_at": 0},
            )

            commits = [
                _commit("c3", "bump spec_version to 500"),
                _commit("c2", "Update Cargo.lock"),
                _commit("c1", "docs: fix typo"),
                _commit("c0", "init"),
            ]
            client = ProtocolScriptClient({key: ([_release("1", "v498")], commits)})
            collector, seen = _collector(store, client)
            result = collector.poll_protocol_github()
            self.assertEqual(result["commits"], 1)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0]["event_name"], PROTOCOL_EVENTS["commit"][1])

    def test_poll_once_isolates_protocol_rate_limit(self) -> None:
        """主网轮询撞限流不能把子网采集状态改成 limited/degraded。"""
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "events.db")
            collector, _ = _collector(store, ProtocolScriptClient({}))
            with patch.object(collector, "poll_once", wraps=collector.poll_once):
                with patch.object(
                    collector, "poll_protocol_github",
                    side_effect=GitHubRateLimitError("rate limit", reset_at="2026-12-06T01:00:00Z"),
                ):
                    result = collector.poll_once()
            self.assertNotIn(result["state"], ("limited", "degraded"))
            self.assertTrue(result["protocol_github"]["rate_limited"])

    def test_simulation_summary_placeholders(self) -> None:
        self.assertEqual(
            _signal_summary("全网 上线：{tag}", 0, {"tag": "v498"}),
            "全网 上线：v498",
        )
        self.assertEqual(
            _signal_summary("全网 更新：{repo}", 0, {}),
            "全网 更新：待核实",
        )
        self.assertEqual(
            _signal_summary("SN{netuid} {old_owner}", 53, {"old_coldkey": "5ABCdefghijklmnop"}),
            "SN53 5ABC…mnop",
        )


if __name__ == "__main__":
    unittest.main()
