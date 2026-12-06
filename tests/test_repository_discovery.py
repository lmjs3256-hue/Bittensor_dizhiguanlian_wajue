"""仓库迁移候选发现与人工确认回归测试（1.0.46）。

覆盖：链上仓库失效时发现同 owner 活跃仓库、fork/归档/过期被排除、
已监控仓库不重复推荐、候选只写候选表不自动接管、人工确认升格为
manual_review 并停用失效映射、manual_review 不被档案校对误停、
SN95 历史遗留一次性修复、模拟信号占位符。
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.event_monitor.github import GitHubCollector
from app.event_monitor.server import _signal_summary
from app.event_monitor.storage import Store, now_iso


_TMP_DIRS: list[tempfile.TemporaryDirectory] = []


def _store() -> tuple[Store, Path]:
    tmp = tempfile.TemporaryDirectory()
    _TMP_DIRS.append(tmp)  # 保持引用，避免临时目录在测试期间被回收
    path = Path(tmp.name) / "events.db"
    store = Store(path)
    return store, Path(tmp.name)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class OwnerScriptClient:
    token = "test-token"

    def __init__(self, repos: dict[str, list[dict]]):
        self.repos = repos
        self.calls: list[str] = []

    def get(self, path: str):
        self.calls.append(path)
        for owner, rows in self.repos.items():
            if f"/orgs/{owner}/repos" in path or f"/users/{owner}/repos" in path:
                return rows
        raise RuntimeError(f"unexpected path {path}")


class RepositoryDiscoveryTests(unittest.TestCase):
    def _failed_chain_repo(self, store: Store, netuid: int = 95,
                           owner: str = "actual-computer",
                           name: str = "actual-subnet-95") -> int:
        repo = store.add_repository({
            "network": "finney", "netuid": netuid, "owner": owner, "name": name,
            "html_url": f"https://github.com/{owner}/{name}",
            "relation_source": "chain_identity",
            "reviewed_by": "chain:SubtensorModule.SubnetIdentitiesV3",
        })
        store.advance_repo_cursor(repo["repository_id"], error="GitHub API HTTP 404: Not Found")
        return int(repo["repository_id"])

    def test_discover_candidates_filters_fork_archived_stale_and_monitored(self) -> None:
        store, _ = _store()
        source_id = self._failed_chain_repo(store)
        rows = [
            {"name": "toks", "owner": {"login": "actual-computer"},
             "html_url": "https://github.com/actual-computer/toks",
             "pushed_at": _now(), "description": "tokenizers", "fork": False,
             "archived": False, "disabled": False},
            {"name": "llama.cpp", "owner": {"login": "actual-computer"},
             "html_url": "https://github.com/actual-computer/llama.cpp",
             "pushed_at": _now(), "description": "fork", "fork": True,
             "archived": False, "disabled": False},
            {"name": "old-repo", "owner": {"login": "actual-computer"},
             "html_url": "https://github.com/actual-computer/old-repo",
             "pushed_at": _now(), "description": "archived", "fork": False,
             "archived": True, "disabled": False},
            {"name": "dead-repo", "owner": {"login": "actual-computer"},
             "html_url": "https://github.com/actual-computer/dead-repo",
             "pushed_at": "2020-01-01T00:00:00Z", "description": "old",
             "fork": False, "archived": False, "disabled": False},
            {"name": "no-push", "owner": {"login": "actual-computer"},
             "html_url": "https://github.com/actual-computer/no-push",
             "pushed_at": "", "description": "no push", "fork": False,
             "archived": False, "disabled": False},
        ]
        collector = GitHubCollector(
            store=store, publish=lambda event, kind: None,
            status=lambda *args: None, client=OwnerScriptClient({"actual-computer": rows}),
        )
        summary = collector.discover_repository_candidates(force=True)
        self.assertEqual(summary["candidates"], 1, summary)
        candidates = store.list_repository_candidates("finney", "pending")
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["name"], "toks")
        self.assertEqual(candidates[0]["source_repository_id"], source_id)

        pending = store.list_repository_candidates("finney", "pending")
        again = collector.discover_repository_candidates(force=True)
        self.assertEqual(again["candidates"], 0)
        self.assertEqual(len(store.list_repository_candidates("finney", "pending")), len(pending))

    def test_discovery_does_not_touch_existing_repository_mapping(self) -> None:
        store, _ = _store()
        source_id = self._failed_chain_repo(store)
        collector = GitHubCollector(
            store=store, publish=lambda event, kind: None,
            status=lambda *args: None,
            client=OwnerScriptClient({"actual-computer": [{
                "name": "toks", "owner": {"login": "actual-computer"},
                "html_url": "https://github.com/actual-computer/toks",
                "pushed_at": _now(), "description": "tokenizers",
                "fork": False, "archived": False, "disabled": False,
            }]}),
        )
        collector.discover_repository_candidates(force=True)
        source = [r for r in store.list_repositories() if r["repository_id"] == source_id][0]
        self.assertEqual(source["active"], 1)
        self.assertEqual(source["relation_source"], "chain_identity")
        self.assertEqual(len(store.list_repositories()), 1)

    def test_confirm_promotes_manual_review_and_deactivates_source(self) -> None:
        store, _ = _store()
        source_id = self._failed_chain_repo(store)
        candidate = store.upsert_repository_candidate({
            "network": "finney", "netuid": 95, "source_repository_id": source_id,
            "owner": "actual-computer", "name": "toks",
            "html_url": "https://github.com/actual-computer/toks",
            "pushed_at": _now(), "description": "tokenizers",
        })
        result = store.confirm_repository_candidate(candidate["candidate_id"], "tester")
        self.assertTrue(result["source_deactivated"])
        repos = {r["repository_id"]: r for r in store.list_repositories()}
        self.assertEqual(repos[source_id]["active"], 0)
        promoted = result["repository"]
        self.assertEqual(promoted["relation_source"], "manual_review")
        self.assertEqual(promoted["active"], 1)
        self.assertEqual(store.list_repository_candidates("finney", "confirmed")[0]["status"], "confirmed")
        with self.assertRaises(ValueError):
            store.confirm_repository_candidate(candidate["candidate_id"], "tester")

    def test_manual_review_survives_reconcile(self) -> None:
        store, _ = _store()
        source_id = self._failed_chain_repo(store)
        manual = store.upsert_reviewed_repository({
            "network": "finney", "netuid": 95, "owner": "actual-computer",
            "name": "toks", "html_url": "https://github.com/actual-computer/toks",
            "reviewed_by": "tester",
        })
        # 链上身份已不再登记旧仓库 → seen 为空；校对只停 chain_identity，不动 manual_review
        store.reconcile_chain_repositories("finney", set())
        rows = {r["repository_id"]: r for r in store.list_repositories()}
        self.assertEqual(rows[int(manual["repository_id"])]["active"], 1)
        self.assertEqual(rows[source_id]["active"], 0)

    def test_sn95_history_repair_is_idempotent(self) -> None:
        store, _ = _store()
        source_id = self._failed_chain_repo(store)
        good = store.upsert_reviewed_repository({
            "network": "finney", "netuid": 95, "owner": "actual-computer",
            "name": "toks", "html_url": "https://github.com/actual-computer/toks",
            "reviewed_by": "1",
        })
        store.add_alert("github:actual-computer/actual-subnet-95", "warning", "404")
        marker = "github:repair-sn95-repository:v1"
        result = store.repair_stale_repository_mapping(
            "finney", 95, "actual-computer", "actual-subnet-95",
            "actual-computer", "toks", marker,
        )
        self.assertTrue(result["repaired"])
        self.assertEqual(result["deactivated"], 1)
        self.assertEqual(result["alerts_resolved"], 1)
        rows = {r["repository_id"]: r for r in store.list_repositories()}
        self.assertEqual(rows[source_id]["active"], 0)
        self.assertEqual(rows[int(good["repository_id"])]["relation_source"], "manual_review")
        self.assertIsNotNone(store.get_cursor(marker))
        repeat = store.repair_stale_repository_mapping(
            "finney", 95, "actual-computer", "actual-subnet-95",
            "actual-computer", "toks", marker,
        )
        self.assertFalse(repeat["repaired"])

    def test_simulation_summary_supports_repo_placeholder(self) -> None:
        text = _signal_summary(
            "SN{netuid} 登记仓库失效，发现疑似迁移仓库 {repo}（待人工确认；模拟）",
            95, {"repo": "actual-computer/toks"},
        )
        self.assertIn("SN95", text)
        self.assertIn("actual-computer/toks", text)
        fallback = _signal_summary("SN{netuid} {repo}", 95, {})
        self.assertIn("待核实", fallback)


if __name__ == "__main__":
    unittest.main()
