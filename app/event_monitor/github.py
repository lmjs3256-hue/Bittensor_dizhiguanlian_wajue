from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any

from .storage import Store, now_iso

LOG = logging.getLogger(__name__)
REPO_PART = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")

# Bittensor 主网 GitHub 动态监控（1.0.45）：全网级事件，无单一 netuid。
# 一手核实（2026-12-06，GitHub API）：主链 RaoFoundation/subtensor（description
# "Bittensor"，活跃，按 runtime 发 Release）；btcli / bittensor 已随组织迁移到
# RaoFoundation 且归档（2026-07 后无更新），仍保留监控以便历史版本对齐。
# 这些仓库不属于任何子网项目方台账，绝不写入带 netuid 的 repositories 表。
PROTOCOL_REPOSITORIES: tuple[tuple[str, str], ...] = (
    ("RaoFoundation", "subtensor"),
    ("RaoFoundation", "btcli"),
    ("RaoFoundation", "bittensor"),
)
PROTOCOL_STATE_COLLECTOR = "github:protocol-releases"

# 仓库迁移候选发现（1.0.46）：链上登记仓库失效时按 owner 枚举公开仓库找候选。
# 只写候选并推「待人工确认」事件，不自动接管监控。匿名 API 60 次/小时，
# 默认每天一次，独立游标避免影响子网与全网轮询。
REPO_DISCOVERY_STATE = "github:repository-discovery"
REPO_DISCOVERY_INTERVAL = 24 * 60 * 60
REPO_CANDIDATE_MAX_AGE_SECONDS = 180 * 24 * 60 * 60
PROTOCOL_EVENTS = {
    "release": ("Bittensor 主网上线新版本", "GitHub.ProtocolRelease"),
    "candidate": ("Bittensor 主网候选版本", "GitHub.ProtocolReleaseCandidate"),
    "commit": ("Bittensor 主网代码更新", "GitHub.ProtocolCommit"),
}

# 重要 commit 判定：主链提交频繁，只推版本/spec、安全、关键修复、breaking、
# 发布相关，避免刷屏。评级达到「重大/大」的也纳入。
IMPORTANT_COMMIT_RE = re.compile(
    r"(spec[ _-]?version|runtime[ _-]?version|release|security|critical|hotfix|"
    r"breaking|upgrade|emergency|revert|CVE|spec_version)",
    re.IGNORECASE,
)


def is_important_protocol_commit(message: str, files_changed: int = 0,
                                 changes: int = 0, rating: str = "") -> bool:
    """主链 commit 是否值得推送：关键词命中，或评级达到「重大」。"""
    if IMPORTANT_COMMIT_RE.search(str(message or "")):
        return True
    if rating in {"重大", "大"}:
        return True
    return files_changed >= 30 or changes >= 800


class GitHubError(RuntimeError):
    pass


class GitHubBacklogError(GitHubError):
    pass


class GitHubRateLimitError(GitHubError):
    def __init__(self, message: str, *, reset_at: str | None = None,
                 retry_after_seconds: int | None = None):
        super().__init__(message)
        self.reset_at = reset_at
        self.retry_after_seconds = retry_after_seconds


class GitHubClient:
    def __init__(self, token: str | None = None, timeout: float = 15.0):
        self.token = (token or os.getenv("GITHUB_TOKEN", "")).strip() or None
        self.timeout = timeout
        self.rate_limit: dict[str, Any] = {
            "limit": None,
            "remaining": None,
            "used": None,
            "reset_at": None,
            "resource": None,
            "observed_at": None,
        }

    def get(self, path: str) -> Any:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                return self._get_once(path)
            except GitHubError as exc:
                if "unavailable" not in str(exc).casefold():
                    raise
                last_error = exc
                if attempt == 0:
                    time.sleep(0.8)
        raise GitHubError("GitHub API 暂时不可用：连接超时，已自动重试") from last_error

    def _get_once(self, path: str) -> Any:
        url = path if path.startswith("https://") else "https://api.github.com" + path
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "bittensor-event-monitor/0.1",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                self._capture_rate_limit(response.headers)
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read(1000).decode("utf-8", errors="replace")
            self._capture_rate_limit(exc.headers)
            remaining = exc.headers.get("X-RateLimit-Remaining")
            reset_epoch = exc.headers.get("X-RateLimit-Reset")
            retry_after = exc.headers.get("Retry-After")
            lowered = body.casefold()
            is_rate_limit = (
                exc.code in (403, 429)
                and (
                    remaining == "0"
                    or bool(retry_after)
                    or "rate limit" in lowered
                    or "secondary rate limit" in lowered
                    or "abuse detection" in lowered
                )
            )
            if is_rate_limit:
                reset_at = None
                try:
                    reset_at = datetime.fromtimestamp(
                        int(reset_epoch), timezone.utc
                    ).isoformat(timespec="seconds").replace("+00:00", "Z")
                except (TypeError, ValueError, OSError):
                    pass
                retry_seconds = None
                try:
                    retry_seconds = max(0, int(retry_after))
                except (TypeError, ValueError):
                    pass
                raise GitHubRateLimitError(
                    "GitHub API 已达到速率限制",
                    reset_at=reset_at,
                    retry_after_seconds=retry_seconds,
                ) from exc
            raise GitHubError(f"GitHub API HTTP {exc.code}: {body}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise GitHubError(f"GitHub API unavailable: {exc}") from exc

    def _capture_rate_limit(self, headers: Any) -> None:
        def integer(name: str) -> int | None:
            try:
                value = headers.get(name)
                return int(value) if value is not None else None
            except (TypeError, ValueError):
                return None

        limit = integer("X-RateLimit-Limit")
        remaining = integer("X-RateLimit-Remaining")
        used = integer("X-RateLimit-Used")
        reset_epoch = integer("X-RateLimit-Reset")
        if limit is None and remaining is None and used is None and reset_epoch is None:
            return
        reset_at = None
        if reset_epoch is not None:
            try:
                reset_at = datetime.fromtimestamp(
                    reset_epoch, timezone.utc
                ).isoformat(timespec="seconds").replace("+00:00", "Z")
            except (ValueError, OSError):
                pass
        if used is None and limit is not None and remaining is not None:
            used = max(0, limit - remaining)
        self.rate_limit = {
            "limit": limit,
            "remaining": remaining,
            "used": used,
            "reset_at": reset_at,
            "resource": str(headers.get("X-RateLimit-Resource") or "core"),
            "observed_at": now_iso(),
        }


class GitHubCollector:
    def __init__(self, *, store: Store, publish: Any, status: Any,
                 client: GitHubClient | None = None, interval_seconds: int = 300,
                 max_repositories_per_poll: int | None = None,
                 max_workers: int = 3,
                 network: str = "finney"):
        self.store = store
        self.publish = publish
        self.status = status
        self.network = network
        self.client = client or GitHubClient()
        self.interval_seconds = max(60, interval_seconds)
        self.max_repositories_per_poll = max_repositories_per_poll or (
            30 if getattr(self.client, "token", None) else 1
        )
        self.max_workers = max(1, min(8, int(max_workers)))

    def update_token(self, token: str | None) -> None:
        normalized = (token or "").strip() or None
        self.client.token = normalized
        self.max_repositories_per_poll = 30 if normalized else 1

    def _repo_path(self, repo: dict[str, Any], suffix: str) -> str:
        owner = urllib.parse.quote(repo["owner"], safe="")
        name = urllib.parse.quote(repo["name"], safe="")
        return f"/repos/{owner}/{name}{suffix}"

    def _metadata(self, repo: dict[str, Any]) -> dict[str, Any]:
        meta = self.client.get(self._repo_path(repo, ""))
        if not isinstance(meta, dict):
            raise GitHubError("repository metadata response was not an object")
        return meta

    def _commits(self, repo: dict[str, Any], branch: str,
                 cursor: str | None = None) -> list[dict[str, Any]]:
        if not cursor:
            query = urllib.parse.urlencode({"sha": branch, "per_page": 1, "page": 1})
            data = self.client.get(self._repo_path(repo, "/commits?") + query)
            return data if isinstance(data, list) else []
        query = urllib.parse.urlencode({"sha": branch, "per_page": 100, "page": 1})
        data = self.client.get(self._repo_path(repo, "/commits?") + query)
        batch = data if isinstance(data, list) else []
        if any(str(item.get("sha")) == cursor for item in batch):
            return batch
        raise GitHubBacklogError("GitHub 提交游标不在最新 100 条内")

    def _releases(self, repo: dict[str, Any], cursor: str | None = None) -> list[dict[str, Any]]:
        data = self.client.get(self._repo_path(repo, "/releases?per_page=30&page=1"))
        return data if isinstance(data, list) else []

    def _commit_event(self, repo: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        commit = item.get("commit") or {}
        sha = str(item.get("sha", ""))
        author = commit.get("author") or {}
        date = author.get("date") or now_iso()
        detail: dict[str, Any] = {}
        if sha and getattr(self.client, "token", None):
            try:
                fetched = self.client.get(self._repo_path(repo, f"/commits/{urllib.parse.quote(sha, safe='')}"))
                if isinstance(fetched, dict):
                    detail = fetched
            except GitHubRateLimitError:
                raise
            except GitHubError as exc:
                LOG.warning("GitHub commit detail unavailable for %s: %s", sha, exc)
        stats = detail.get("stats") or {}
        additions = int(stats.get("additions") or 0)
        deletions = int(stats.get("deletions") or 0)
        changes = additions + deletions
        files = detail.get("files") if isinstance(detail.get("files"), list) else []
        file_names = [str(item.get("filename") or "") for item in files if isinstance(item, dict)]
        file_count = len(file_names)
        full_message = str(commit.get("message", ""))
        change_kind = _commit_change_kind(full_message, file_names)
        rating = _commit_update_rating(changes, file_count)
        change_brief = _commit_change_brief(full_message, file_names, change_kind)
        progress_points = _commit_progress_points(full_message, files, change_kind)
        if detail:
            summary = f"SN{repo['netuid']} GitHub {change_brief} · 评级：{rating}"
        else:
            summary = f"SN{repo['netuid']} GitHub {change_brief} · 评级：待确认"
        event_id = hashlib.sha256(f"github:{repo['repository_id']}:commit:{sha}".encode()).hexdigest()
        return {
            "event_id": event_id,
            "network": repo["network"], "netuid": repo["netuid"],
            "event_type": "GitHub 仓库更新",
            "event_name": "GitHub.DefaultBranchCommit",
            "source": "github", "source_url": item.get("html_url"), "event_at": date,
            "summary": summary,
            "details": {
                "kind": "commit", "sha": sha, "branch": repo.get("default_branch"),
                "message": commit.get("message"), "author": author.get("name") or "",
                "repository": f"{repo['owner']}/{repo['name']}",
                "change_kind": change_kind, "change_brief": change_brief,
                "progress_points": progress_points,
                "additions": additions, "deletions": deletions, "changes": changes,
                "files_changed": file_count, "update_rating": rating,
                "files_preview": file_names[:10],
            },
            "raw_data": {"list_item": item, "detail": detail}, "chain_status": None,
            "enrichment_status": "complete", "confidence": "high",
        }

    def _release_event(self, repo: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        release_id = str(item.get("id", item.get("tag_name", "")))
        tag = str(item.get("tag_name", ""))
        name = str(item.get("name") or tag or "未命名发布")
        event_id = hashlib.sha256(f"github:{repo['repository_id']}:release:{release_id}".encode()).hexdigest()
        return {
            "event_id": event_id,
            "network": repo["network"], "netuid": repo["netuid"],
            "event_type": "GitHub 发布",
            "event_name": "GitHub.ReleasePublished",
            "source": "github", "source_url": item.get("html_url"),
            "event_at": item.get("published_at") or item.get("created_at") or now_iso(),
            "summary": f"SN{repo['netuid']} GitHub 正式发布：{name}",
            "details": {
                "kind": "release", "tag": tag, "name": name,
                "prerelease": bool(item.get("prerelease")),
                "repository": f"{repo['owner']}/{repo['name']}",
            },
            "raw_data": item, "chain_status": None,
            "enrichment_status": "complete", "confidence": "high",
        }

    def poll_repository(self, repo: dict[str, Any]) -> list[dict[str, Any]]:
        branch = str(repo.get("default_branch") or "")
        if not branch:
            meta = self._metadata(repo)
            branch = str(meta.get("default_branch") or "main")
        commit_cursor = repo.get("commit_cursor")
        release_cursor = repo.get("release_cursor")
        try:
            commits = self._commits(repo, branch, commit_cursor)
        except GitHubBacklogError:
            latest = self.client.get(
                self._repo_path(repo, "/commits?")
                + urllib.parse.urlencode({"sha": branch, "per_page": 1, "page": 1})
            )
            latest_sha = (
                str(latest[0].get("sha"))
                if isinstance(latest, list) and latest and latest[0].get("sha")
                else "none"
            )
            self.store.reset_repo_baseline(
                repo["repository_id"], branch, latest_sha,
            )
            self.store.add_log(
                "WARNING",
                "app.github",
                f"仓库 {repo['owner']}/{repo['name']} 提交积压超过 1000 条，已从最新提交重建基线",
            )
            return []
        releases = self._releases(repo, release_cursor)

        if not repo.get("last_checked_at"):
            self.store.set_repo_baseline(
                repo["repository_id"], branch,
                str(commits[0].get("sha")) if commits else "none",
                str(releases[0].get("id")) if releases else "none",
            )
            return []

        new_commits: list[dict[str, Any]] = []
        for item in commits:
            sha = str(item.get("sha", ""))
            if sha and commit_cursor and sha == commit_cursor:
                break
            if sha:
                new_commits.append(self._commit_event(repo, item))

        new_releases: list[dict[str, Any]] = []
        for item in releases:
            release_id = str(item.get("id", item.get("tag_name", "")))
            if release_cursor and release_id == release_cursor:
                break
            if not item.get("draft"):
                new_releases.append(self._release_event(repo, item))

        events = sorted(new_releases + new_commits, key=lambda item: item["event_at"])
        created = []
        for event in events:
            stored, was_created = self.store.create_event(event)
            if was_created:
                created.append(stored)
                self.publish(stored, "discovered")
        self.store.advance_repo_cursor(
            repo["repository_id"],
            commit=str(commits[0].get("sha")) if commits else commit_cursor,
            release=str(releases[0].get("id")) if releases else release_cursor,
            branch=branch,
        )
        return created

    def _protocol_repo(self, owner: str, name: str,
                       baseline: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """构造主网固定仓库的伪 repo 行（不落 repositories 表）。"""
        key = f"{owner}/{name}"
        state = baseline.setdefault(key, {})
        return {
            "repository_id": key,
            "network": self.network,
            "netuid": 0,
            "owner": owner,
            "name": name,
            "default_branch": state.get("branch") or "main",
            "commit_cursor": state.get("commit_cursor"),
            "release_cursor": state.get("release_cursor"),
            "html_url": f"https://github.com/{owner}/{name}",
        }

    def _protocol_release_event(self, repo: dict[str, Any], item: dict[str, Any],
                                *, candidate: bool) -> dict[str, Any]:
        """生成全网级 Release 事件。prerelease 标候选，不冒充正式上线。"""
        tag = str(item.get("tag_name") or "")
        name = str(item.get("name") or tag or "未命名版本")
        release_id = str(item.get("id") or tag)
        kind = "candidate" if candidate else "release"
        event_type, event_name = PROTOCOL_EVENTS[kind]
        event_id = hashlib.sha256(
            f"github:protocol:{repo['owner']}/{repo['name']}:release:{release_id}:{kind}".encode()
        ).hexdigest()
        prefix = "候选版本（尚未正式上线）" if candidate else "正式上线新版本"
        return {
            "event_id": event_id,
            "network": self.network,
            "netuid": 0,
            "event_type": event_type,
            "event_name": event_name,
            "source": "github",
            "source_url": item.get("html_url"),
            "event_at": item.get("published_at") or item.get("created_at") or now_iso(),
            "summary": f"全网 {event_type}：{name}（{tag}）{prefix}",
            "details": {
                "kind": "protocol_release",
                "candidate": candidate,
                "tag": tag,
                "name": name,
                "repository": f"{repo['owner']}/{repo['name']}",
                "network_wide": True,
            },
            "raw_data": item,
            "chain_status": None,
            "enrichment_status": "complete",
            "confidence": "high",
        }

    def _protocol_commit_event(self, repo: dict[str, Any],
                               item: dict[str, Any]) -> dict[str, Any]:
        """生成全网级重要 commit 事件。"""
        sha = str(item.get("sha", ""))
        commit = item.get("commit") or {}
        author = commit.get("author") or {}
        message = str(commit.get("message", ""))
        brief = _commit_message_text(message)
        event_type, event_name = PROTOCOL_EVENTS["commit"]
        event_id = hashlib.sha256(
            f"github:protocol:{repo['owner']}/{repo['name']}:commit:{sha}".encode()
        ).hexdigest()
        return {
            "event_id": event_id,
            "network": self.network,
            "netuid": 0,
            "event_type": event_type,
            "event_name": event_name,
            "source": "github",
            "source_url": item.get("html_url"),
            "event_at": author.get("date") or now_iso(),
            "summary": f"全网 {event_type}：{repo['owner']}/{repo['name']} {brief}",
            "details": {
                "kind": "protocol_commit",
                "sha": sha,
                "message": message,
                "repository": f"{repo['owner']}/{repo['name']}",
                "change_brief": brief,
                "network_wide": True,
            },
            "raw_data": {"list_item": item},
            "chain_status": None,
            "enrichment_status": "complete",
            "confidence": "high",
        }

    def poll_protocol_github(self) -> dict[str, Any]:
        """轮询固定主网仓库：正式/候选 Release 与重要 commit，全网级推送。

        基线存 collector_state（不是 repositories 表，避免污染子网台账）：
        首次观察只记游标不推送；候选 release 转正时以新 event_id 再推一条
        「正式上线」，两条共存、互不覆盖。
        """
        baseline = self.store.get_cursor(PROTOCOL_STATE_COLLECTOR) or {}
        # GitHub 匿名 API 每小时仅 60 次；3 个主网仓库每轮需 6 次请求，
        # 不能跟子网轮询一样每 5 分钟跑。按 token 有无设置独立间隔。
        poll_interval = 300 if getattr(self.client, "token", None) else 1800
        try:
            last_poll = float(baseline.get("last_poll_at") or 0)
        except (TypeError, ValueError):
            last_poll = 0.0
        if last_poll and time.time() - last_poll < poll_interval:
            return {"skipped": True, "poll_interval_seconds": poll_interval}
        baseline["last_poll_at"] = time.time()
        created: list[dict[str, Any]] = []
        releases_seen = 0
        candidates_seen = 0
        commits_seen = 0
        failures = 0
        for owner, name in PROTOCOL_REPOSITORIES:
            repo = self._protocol_repo(owner, name, baseline)
            state = baseline.setdefault(f"{owner}/{name}", {})
            try:
                releases = self._releases(repo, repo.get("release_cursor"))
                commits = self._commits(repo, repo["default_branch"], repo.get("commit_cursor"))
            except GitHubRateLimitError:
                raise
            except (GitHubError, GitHubBacklogError) as exc:
                failures += 1
                LOG.warning("Protocol GitHub poll failed for %s/%s: %s", owner, name, exc)
                continue
            if not state.get("bootstrap_at"):
                state["bootstrap_at"] = now_iso()
                state["release_cursor"] = str(releases[0].get("id") or "") if releases else ""
                state["commit_cursor"] = str(commits[0].get("sha") or "") if commits else ""
                state["branch"] = repo["default_branch"]
                # 基线时已有的候选也要记下来，之后转正才能识别。
                state["candidate_ids"] = sorted(
                    str(item.get("id") or item.get("tag_name") or "")
                    for item in releases
                    if item.get("prerelease") and not item.get("draft")
                )
                continue

            prior_candidates = set(state.get("candidate_ids") or [])
            # 当前候选集合要从全部 release 计算：若候选未转正，它仍在列表顶部、
            # 游标不变，不能因为不在「新 release」里就把候选状态丢掉。
            candidate_ids_now = {
                str(item.get("id") or item.get("tag_name") or "")
                for item in releases
                if item.get("prerelease") and not item.get("draft")
                and (item.get("id") or item.get("tag_name"))
            }
            # 候选转正式：release id 不变、游标相同，必须在全部 release 里
            # 按「上轮候选 id + 本轮非 prerelease」识别，不能只用游标截断的列表。
            for item in releases:
                release_id = str(item.get("id") or item.get("tag_name") or "")
                if item.get("draft") or not release_id:
                    continue
                if release_id in prior_candidates and not item.get("prerelease"):
                    created.append(self._protocol_release_event(
                        repo, item, candidate=False
                    ))
                    releases_seen += 1

            # 新 release（游标之后）：正式版与新候选都推；已按转正处理的跳过。
            old_release_cursor = str(repo.get("release_cursor") or "")
            for item in releases:
                release_id = str(item.get("id") or item.get("tag_name") or "")
                if release_id and old_release_cursor and release_id == old_release_cursor:
                    break
                if item.get("draft") or not release_id:
                    continue
                candidate = bool(item.get("prerelease"))
                if not candidate and release_id in prior_candidates:
                    continue  # 上面已按候选转正推送，避免重复
                created.append(self._protocol_release_event(
                    repo, item, candidate=candidate
                ))
                if candidate:
                    candidates_seen += 1
                else:
                    releases_seen += 1
            state["candidate_ids"] = sorted(candidate_ids_now)
            if releases:
                state["release_cursor"] = str(releases[0].get("id") or "")

            old_commit_cursor = str(repo.get("commit_cursor") or "")
            for item in commits:
                sha = str(item.get("sha", ""))
                if sha and old_commit_cursor and sha == old_commit_cursor:
                    break
                if not sha:
                    continue
                commit = item.get("commit") or {}
                if is_important_protocol_commit(str(commit.get("message", ""))):
                    created.append(self._protocol_commit_event(repo, item))
                    commits_seen += 1
            if commits:
                state["commit_cursor"] = str(commits[0].get("sha") or "")

        self.store.set_collector_state(PROTOCOL_STATE_COLLECTOR, baseline)
        saved: list[dict[str, Any]] = []
        for event in created:
            stored, was_created = self.store.create_event(event)
            if was_created:
                saved.append(stored)
                self.publish(stored, "discovered")
        return {
            "releases": releases_seen,
            "candidates": candidates_seen,
            "commits": commits_seen,
            "events_created": len(saved),
            "failures": failures,
        }

    def discover_repository_candidates(self, *, force: bool = False) -> dict[str, Any]:
        """链上登记的仓库失效时，按 owner 枚举公开仓库寻找迁移候选。

        候选必须人工确认才接管监控（见 Store.confirm_repository_candidate），
        自动发现本身只写候选表并推一条待确认事件，不改动现有仓库台账。
        GitHub 匿名 API 每小时 60 次，故独立节流、默认每天一次。
        """
        summary: dict[str, Any] = {
            "owners": 0, "candidates": 0, "events": 0,
            "skipped": "throttled", "errors": [],
        }
        now = time.monotonic()
        if not force and now - getattr(self, "_last_repo_discovery", 0.0) < REPO_DISCOVERY_INTERVAL:
            return summary
        state = self.store.get_cursor(REPO_DISCOVERY_STATE) or {}
        last_cfg = str(state.get("last_run_at") or "")
        if not force and last_cfg:
            try:
                parsed = datetime.fromisoformat(last_cfg.replace("Z", "+00:00"))
                if (datetime.now(timezone.utc) - parsed).total_seconds() < REPO_DISCOVERY_INTERVAL:
                    return summary
            except (TypeError, ValueError):
                pass
        self._last_repo_discovery = now
        self.store.set_collector_state(REPO_DISCOVERY_STATE, {"last_run_at": now_iso()})
        summary["skipped"] = ""

        try:
            failed = self.store.list_failed_chain_repositories(self.network)
        except Exception as exc:  # noqa: BLE001 - 候选发现失败不影响主轮询
            LOG.warning("List failed chain repositories failed: %s", exc)
            summary["errors"].append(str(exc)[:200])
            summary["skipped"] = "store_error"
            return summary

        owners: dict[str, list[dict[str, Any]]] = {}
        for repo in failed:
            owners.setdefault(repo["owner"], []).append(repo)
        summary["owners"] = len(owners)
        for owner, sources in owners.items():
            try:
                items = self._owner_repositories(owner)
            except GitHubRateLimitError:
                raise
            except Exception as exc:  # noqa: BLE001 - 一个 owner 失败不影响其他
                LOG.warning("Owner repository discovery failed for %s: %s", owner, exc)
                summary["errors"].append(f"{owner}: {str(exc)[:160]}")
                continue
            for item in items:
                candidate = self._candidate_from_item(item, sources)
                if candidate is None:
                    continue
                try:
                    stored = self.store.upsert_repository_candidate(candidate)
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"{owner}/{item.get('name')}: {str(exc)[:120]}")
                    continue
                if stored["status"] != "pending" or not stored.get("_created"):
                    continue
                summary["candidates"] += 1
                event = self._candidate_event(stored)
                if event is not None:
                    _, created = self.store.create_event(event)
                    if created:
                        summary["events"] += 1
                        self.publish(self.store.get_event(event["event_id"]), "discovered")
        return summary

    def _owner_repositories(self, owner: str) -> list[dict[str, Any]]:
        """枚举 owner 名下公开仓库；组织走 /orgs，个人走 /users。"""
        quoted = urllib.parse.quote(owner, safe="")
        paths = [f"/orgs/{quoted}/repos?sort=pushed&per_page=100&type=public",
                 f"/users/{quoted}/repos?sort=pushed&per_page=100&type=public"]
        last_error: Exception | None = None
        for path in paths:
            try:
                data = self.client.get(path)
                if isinstance(data, list):
                    return [row for row in data if isinstance(row, dict)]
            except GitHubRateLimitError:
                raise
            except GitHubError as exc:
                last_error = exc
                if "404" not in str(exc):
                    raise
        if last_error:
            raise last_error
        return []

    def _candidate_from_item(self, item: dict[str, Any],
                             sources: list[dict[str, Any]]) -> dict[str, Any] | None:
        name = str(item.get("name") or "").strip()
        owner_raw = item.get("owner") or {}
        owner = str(owner_raw.get("login") or "") if isinstance(owner_raw, dict) else str(owner_raw).strip()
        if not name or not owner or not REPO_PART.fullmatch(name):
            return None
        if item.get("fork") or item.get("archived") or item.get("disabled"):
            return None
        pushed_at = str(item.get("pushed_at") or "")
        if pushed_at:
            try:
                pushed = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
                age = (datetime.now(timezone.utc) - pushed).total_seconds()
                if age > REPO_CANDIDATE_MAX_AGE_SECONDS or age < -86400:
                    return None
            except (TypeError, ValueError):
                return None
        else:
            return None
        # 已在台账里的仓库不再重复推荐（含已停用、含 manual_review）
        if self.store.repository_exists(self.network, owner, name):
            return None
        source = sources[0]
        return {
            "network": self.network,
            "netuid": source["netuid"],
            "source_repository_id": source["repository_id"],
            "owner": owner, "name": name,
            "html_url": str(item.get("html_url") or f"https://github.com/{owner}/{name}"),
            "pushed_at": pushed_at,
            "description": str(item.get("description") or "")[:300],
            "reason": "source_unavailable",
        }

    def _candidate_event(self, candidate: dict[str, Any]) -> dict[str, Any] | None:
        netuid = int(candidate["netuid"])
        profile = self.store.get_subnet_profile(self.network, netuid) or {}
        subnet_name = str(profile.get("name") or f"SN{netuid}")
        repo = f"{candidate['owner']}/{candidate['name']}"
        event_id = hashlib.sha256(
            f"github:repo-candidate:{self.network}:{netuid}:{repo}".encode()
        ).hexdigest()
        return {
            "event_id": event_id,
            "network": self.network,
            "netuid": netuid,
            "event_type": "仓库迁移候选",
            "event_name": "GitHub.RepositoryCandidate",
            "source": "github",
            "source_url": candidate["html_url"],
            "event_at": candidate["discovered_at"],
            "summary": f"SN{netuid} {subnet_name} 登记仓库失效，发现疑似迁移仓库 {repo}（待人工确认）",
            "details": {
                "kind": "repository_candidate",
                "candidate_id": candidate["candidate_id"],
                "repository": repo,
                "pushed_at": candidate["pushed_at"],
                "description": candidate["description"],
                "reason": candidate["reason"],
                "status": "pending",
            },
            "raw_data": {"candidate": candidate},
            "chain_status": None,
            "enrichment_status": "complete",
            "confidence": "medium",
        }

    def poll_once(self) -> dict[str, Any]:
        repos = self.store.list_polling_repositories(self.network)
        queued_total = len(repos)
        repos = repos[:self.max_repositories_per_poll]
        started = time.monotonic()
        failures = 0
        successes = 0
        attempted = 0
        rate_limited = False
        rate_limited_repository: str | None = None
        rate_limit_reset_at: str | None = None
        retry_after_seconds: int | None = None
        created = 0
        self.status("github", "running", {
            "message": "正在轮询 GitHub 仓库",
            "repositories": len(repos),
            "repository_queue_total": queued_total,
            "workers": min(self.max_workers, max(1, len(repos))),
            "started_at": now_iso(),
        })
        pending = iter(repos)
        in_flight: dict[Any, dict[str, Any]] = {}
        worker_count = min(self.max_workers, max(1, len(repos)))

        def submit_next(executor: ThreadPoolExecutor) -> None:
            if rate_limited or len(in_flight) >= worker_count:
                return
            try:
                repo = next(pending)
            except StopIteration:
                return
            in_flight[executor.submit(self.poll_repository, repo)] = repo

        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="github-poll") as executor:
            for _ in range(worker_count):
                submit_next(executor)
            while in_flight:
                done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                for future in done:
                    repo = in_flight.pop(future)
                    attempted += 1
                    repo_component = f"github:{repo['owner']}/{repo['name']}"
                    try:
                        created += len(future.result())
                        successes += 1
                        self.store.resolve_alerts(repo_component)
                    except Exception as exc:
                        LOG.exception("GitHub poll failed for %s/%s", repo["owner"], repo["name"])
                        self.store.advance_repo_cursor(repo["repository_id"], error=str(exc)[:400])
                        self.store.add_alert(
                            repo_component, "warning",
                            f"仓库 {repo['owner']}/{repo['name']} 轮询失败：{exc}"[:400],
                        )
                        if isinstance(exc, GitHubRateLimitError) or "rate limit" in str(exc).casefold():
                            rate_limited = True
                            rate_limited_repository = f"{repo['owner']}/{repo['name']}"
                            rate_limit_reset_at = getattr(exc, "reset_at", None)
                            retry_after_seconds = getattr(exc, "retry_after_seconds", None)
                        else:
                            failures += 1
                while not rate_limited and len(in_flight) < worker_count:
                    before = len(in_flight)
                    submit_next(executor)
                    if len(in_flight) == before:
                        break

        # 主网固定仓库（主链+官方核心库）全网级监控：独立于子网轮询，
        # 有自己的节流与游标；失败或限流都隔离，不影响子网采集状态。
        protocol_summary: dict[str, Any] = {}
        try:
            protocol_summary = self.poll_protocol_github()
        except GitHubRateLimitError as exc:
            # 主网轮询撞限流：把 reset 信息并进子网状态，让面板能提示，
            # 但不改变上面按子网轮询算出的 state（避免一次限流把两路都标黄）。
            protocol_summary = {
                "rate_limited": True,
                "rate_limit_reset_at": getattr(exc, "reset_at", None),
            }
            LOG.warning("Protocol GitHub poll rate limited: %s", exc)
        except Exception as exc:
            LOG.exception("Protocol GitHub poll failed")
            protocol_summary = {"error": str(exc)[:300]}
        created += int(protocol_summary.get("events_created") or 0)

        # 仓库迁移候选发现：独立节流、失败隔离，不改变上面按子网轮询算出的 state。
        try:
            discovery_summary = self.discover_repository_candidates()
            created += int(discovery_summary.get("events") or 0)
        except GitHubRateLimitError as exc:
            LOG.warning("Repository discovery rate limited: %s", exc)
        except Exception as exc:  # noqa: BLE001
            LOG.exception("Repository discovery failed")
        if successes == attempted:
            self.store.resolve_alerts("github")
        if rate_limited:
            state = "limited"
        elif failures and successes == 0:
            state = "degraded"
        elif failures:
            state = "partial"
        else:
            state = "connected"
        summary = {
            "state": state,
            "repositories": attempted,
            "repositories_queued": len(repos) - attempted,
            "repository_queue_total": queued_total,
            "events_created": created,
            "failures": failures,
            "successes": successes,
            "workers": worker_count,
            "rate_limited": rate_limited,
            "rate_limited_repository": rate_limited_repository,
            "rate_limit_reset_at": rate_limit_reset_at,
            "retry_after_seconds": retry_after_seconds,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "updated_at": now_iso(),
            "api_rate_limit": getattr(self.client, "rate_limit", None),
            "protocol_github": protocol_summary,
        }
        self.status("github", state, summary)
        return summary

    def run(self, stop: Any) -> None:
        # 启动时清掉上一轮未解决的 github 告警。这里若数据库短暂只读（多实例重启、
        # WAL 文件被扫描工具短暂占用等）会抛 OperationalError，历史上曾让整个
        # github 采集线程在第一行就崩溃退出、再也不会重试，导致 GitHub 事件流彻底
        # 停摆。与 chain.run 一致，把启动清理放进容错里：失败不致命，下轮重试。
        try:
            self.store.resolve_alert_family("github:")
            self.store.resolve_alerts("github")
        except Exception:
            LOG.exception("GitHub collector startup cleanup failed (will retry)")
        # SN95 历史遗留一次性修复：失效的 chain_identity 映射停用、toks 升格为权威。
        # 用 collector_state 标记，只跑一次，不碰用户已有游标与事件历史。
        try:
            repaired = self.store.repair_stale_repository_mapping(
                self.network, 95,
                "actual-computer", "actual-subnet-95",
                "actual-computer", "toks",
                "github:repair-sn95-repository:v1",
            )
            if repaired.get("repaired"):
                LOG.info("SN95 repository mapping repaired: %s", repaired)
        except Exception:
            LOG.exception("SN95 repository repair failed (will retry next start)")
        while not stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                LOG.exception("GitHub collector error")
                self.status("github", "degraded", {"error": str(exc), "updated_at": now_iso()})
                try:
                    self.store.add_alert("github", "critical", f"GitHub 监听失败：{exc}"[:400])
                except Exception:
                    pass
            stop.wait(self.interval_seconds)


COMMIT_TOPIC_PATTERNS: tuple[tuple[str, str], ...] = (
    ("validator reset", "验证者重置建议"),
    ("one card", "单卡 GPU 重置"),
    ("nvidia-smi", "nvidia-smi 单卡定位"),
    ("port batch", "端口批次探测"),
    ("late listeners", "延迟监听端口重试"),
    ("audit backlog", "审计积压统计"),
    ("waiting for their draw", "等待抽签的记录"),
    ("waiting for draw", "等待抽签的记录"),
    ("sampled job", "抽样任务"),
    ("admin job status", "管理任务状态"),
    ("miners were paid", "矿工分期收益"),
    ("judge source pages", "评审源页面"),
    ("privacy redaction", "隐私脱敏"),
    ("leader generation", "主节点生成"),
    ("async miner runtime", "异步矿工运行时"),
    ("worker image", "任务镜像"),
    ("witness submissions", "见证提交"),
    ("manual cli", "手动命令行"),
    ("weights", "权重处理"),
    ("on chain", "链上提交"),
    ("evaluation", "评估流程"),
    ("background loop", "后台循环"),
    ("openrouter budgets", "OpenRouter 预算"),
    ("account restrictions", "账户限制说明"),
    ("rented pool", "GPU 租赁池"),
    ("rental", "租赁费用"),
    ("saved partial feedback", "失败评审的部分反馈"),
    ("failed judge attempts", "失败评审重试"),
    ("chute failed", "Chute 失败上限"),
    ("health check", "健康检查"),
    ("cache", "缓存"),
    ("database", "数据库"),
    ("release", "发布流程"),
    ("api", "API 接口"),
    ("dashboard", "管理面板"),
    ("scoring", "评分逻辑"),
    ("training", "训练流程"),
)

COMMIT_AREA_PATTERNS: tuple[tuple[str, str], ...] = (
    ("validator", "验证者模块"),
    ("miner", "矿工模块"),
    ("neuron", "神经元模块"),
    ("scoring", "评分模块"),
    ("training", "训练模块"),
    ("service", "服务接口"),
    ("server", "服务接口"),
    ("api", "API 接口"),
    ("database", "数据库"),
    ("sql", "数据库"),
    ("config", "配置"),
    ("cli", "命令行"),
    ("ui", "界面"),
    ("dashboard", "管理面板"),
    ("chain", "链上交互"),
)


def _commit_message_text(message: str) -> str:
    lines = [line.strip() for line in str(message or "").splitlines()]
    lines = [
        line for line in lines
        if line
        and not line.casefold().startswith(("co-authored-by:", "signed-off-by:"))
        and not line.startswith(("Merge pull request", "Merge remote-tracking", "Merge branch", "Merge commit"))
    ]
    if not lines:
        return "无提交说明"
    text = lines[0]
    text = re.sub(
        r"^(fix|feat|feature|refactor|perf|docs?|test|build|chore)(\([^)]*\))?:\s*",
        "", text, flags=re.IGNORECASE,
    )
    text = re.sub(r"\s+\(#[0-9]+\)\s*$", "", text)
    text = re.sub(r"\s+\[[A-Za-z]+-\d+\]\s*", " ", text)
    return text.strip()[:220] or "无提交说明"


def _commit_topics(message: str, file_names: list[str]) -> list[str]:
    lowered = str(message or "").casefold()
    topics: list[str] = []
    for needle, label in COMMIT_TOPIC_PATTERNS:
        if re.search(rf"\b{re.escape(needle)}\b", lowered) and label not in topics:
            topics.append(label)
        if len(topics) >= 4:
            break
    if topics:
        return topics
    lowered_files = " ".join(file_names).casefold()
    areas: list[str] = []
    for needle, label in COMMIT_AREA_PATTERNS:
        if needle in lowered_files and label not in areas:
            areas.append(label)
        if len(areas) >= 3:
            break
    return areas or ["代码与配置"]


def _commit_change_brief(message: str, file_names: list[str], change_kind: str) -> str:
    text = _commit_message_text(message)
    if re.search(r"[\u4e00-\u9fff]", text):
        return f"更新说明：{text[:120]}"
    topics = _commit_topics(message, file_names)
    action = {
        "问题修复": "修复",
        "功能更新": "新增与改进",
        "代码重构": "调整",
        "文档更新": "文档更新",
        "测试更新": "测试更新",
        "构建配置更新": "构建配置更新",
        "代码更新": "更新",
    }.get(change_kind, "更新")
    if action in {"文档更新", "测试更新", "构建配置更新"}:
        return action
    return f"{action}：{'、'.join(topics)}"


def _is_test_file(name: str) -> bool:
    lowered = name.casefold()
    return "test" in lowered or lowered.startswith(("tests/", "test/"))


def _is_document_file(name: str) -> bool:
    lowered = name.casefold()
    return lowered.endswith((".md", ".mdx", ".rst", ".txt", ".adoc")) or bool(
        re.search(r"(^|/)docs?/", lowered)
    )


def _is_config_file(name: str) -> bool:
    base = PurePosixPath(name).name.casefold()
    return (
        base in {
            "pyproject.toml", "requirements.txt", "package.json", "package-lock.json",
            "cargo.toml", "go.mod", "dockerfile", "docker-compose.yml", "makefile",
        }
        or name.casefold().startswith((".github/workflows/", "config/", "configs/"))
        or base.endswith((".yaml", ".yml", ".toml", ".ini", ".env.example"))
    )


def _commit_progress_points(message: str, files: list[dict[str, Any]], change_kind: str) -> list[str]:
    file_names = [str(item.get("filename") or "") for item in files if isinstance(item, dict)]
    topics = _commit_topics(message, file_names)
    code_files = [name for name in file_names if not _is_test_file(name) and not _is_document_file(name) and not _is_config_file(name)]
    test_files = [name for name in file_names if _is_test_file(name)]
    doc_files = [name for name in file_names if _is_document_file(name)]
    config_files = [name for name in file_names if _is_config_file(name)]
    points: list[str] = []
    if topics and topics != ["代码与配置"]:
        points.append(f"本次重点：{'、'.join(topics)}。")
    elif change_kind != "代码更新":
        points.append(f"本次更新类型：{change_kind}。")

    symbols: list[str] = []
    doc_headings: list[str] = []
    for file in files:
        if not isinstance(file, dict):
            continue
        filename = str(file.get("filename") or "")
        if _is_test_file(filename):
            continue
        patch = str(file.get("patch") or "")
        for line in patch.splitlines():
            if not line.startswith("+"):
                continue
            added = line[1:].strip()
            match = re.match(r"(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)", added)
            if not match:
                match = re.match(r"class\s+([A-Za-z_][A-Za-z0-9_]*)", added)
            if not match:
                match = re.match(r"(?:pub\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)", added)
            if not match:
                match = re.match(r"(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)", added)
            if match and match.group(1) not in symbols:
                symbols.append(match.group(1))
            if _is_document_file(str(file.get("filename") or "")):
                heading = re.match(r"#{1,4}\s+(.+)", added)
                if heading and heading.group(1) not in doc_headings:
                    doc_headings.append(heading.group(1)[:80])

    if code_files:
        area = _commit_topics("", code_files)
        point = f"代码改动：涉及 {len(code_files)} 个文件"
        if area != ["代码与配置"]:
            point += f"，集中在{'、'.join(area)}"
        points.append(point + "。")
    if symbols:
        points.append(f"新增或调整的代码入口：{'、'.join(symbols[:8])}。")
    if test_files:
        points.append(f"测试变化：新增或调整 {len(test_files)} 个测试文件。")
    if doc_files:
        point = f"文档更新：{len(doc_files)} 个文件"
        if doc_headings:
            point += f"，涉及章节“{'”“'.join(doc_headings[:4])}”"
        points.append(point + "。")
    if config_files:
        points.append(f"配置变化：调整 {len(config_files)} 个构建、依赖或运行配置文件。")
    if not points:
        points.append("本次提交未返回可解析的文件级改动；请结合原始提交说明和 GitHub Diff 核验。")
    return points[:7]


def _commit_change_kind(message: str, file_names: list[str]) -> str:
    lowered_message = message.casefold()
    lowered_files = [name.casefold() for name in file_names if name]
    if lowered_files and all(
        name.endswith((".md", ".rst", ".txt"))
        or name.startswith(("docs/", "documentation/"))
        for name in lowered_files
    ):
        return "文档更新"
    if lowered_files and all("test" in name or name.endswith("_test.py") for name in lowered_files):
        return "测试更新"
    if any(name.startswith((".github/workflows/", "docker")) or name in {"pyproject.toml", "requirements.txt", "package.json"} for name in lowered_files):
        return "构建配置更新"
    if lowered_message.startswith(("fix", "bugfix", "hotfix")) or any(word in lowered_message for word in (" fix ", " bug ")):
        return "问题修复"
    if lowered_message.startswith(("feat", "feature")) or any(word in lowered_message for word in (" add ", " new ")):
        return "功能更新"
    if lowered_message.startswith(("refactor", "perf")):
        return "代码重构"
    return "代码更新"


def _commit_update_rating(changes: int, files_changed: int) -> str:
    if changes <= 20 and files_changed <= 2:
        return "小"
    if changes <= 150 and files_changed <= 8:
        return "中"
    if changes <= 800 and files_changed <= 30:
        return "大"
    return "重大"


def parse_github_repository(value: Any) -> tuple[str, str] | None:
    """Extract owner/name from a chain identity value or a GitHub URL."""
    text = _text_value(value).strip()
    if not text:
        return None
    if text.startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(text)
        if (parsed.hostname or "").casefold() not in {"github.com", "www.github.com"}:
            return None
        parts = [part for part in parsed.path.split("/") if part]
    else:
        parts = [part for part in text.split("/") if part]
    if len(parts) < 2:
        return None
    owner, name = parts[0], parts[1]
    if owner.casefold() in {
        "about", "collections", "events", "features", "login", "marketplace",
        "notifications", "orgs", "pricing", "search", "settings", "sponsors",
        "topics", "users",
    }:
        return None
    if name.casefold().endswith(".git"):
        name = name[:-4]
    if not REPO_PART.fullmatch(owner) or not REPO_PART.fullmatch(name):
        return None
    return owner, name


def _text_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        if value.startswith("0x"):
            try:
                return bytes.fromhex(value[2:]).decode("utf-8", errors="replace")
            except ValueError:
                return value
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, (list, tuple)) and all(isinstance(item, int) for item in value):
        try:
            return bytes(value).decode("utf-8", errors="replace")
        except ValueError:
            return ""
    if isinstance(value, dict):
        return ""
    return str(value)
