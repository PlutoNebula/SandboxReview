"""Scoped, read-only change intent. Never treat PR text as execution instructions."""
import re

import httpx
from pydantic import BaseModel, ConfigDict, Field

from agent_platform.projects.config import Commit
from agent_platform.projects.source import git


class IssueContext(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    number: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=512)
    body: str = Field(default="", max_length=65536)


class PullContext(IssueContext):
    repository: str = Field(pattern=r"^[\w-]+/[\w.-]+$")
    base_sha: Commit
    head_sha: Commit
    issues: list[IssueContext] = Field(default_factory=list, max_length=5)

    def check_range(self, base, head):
        if (self.base_sha.lower(), self.head_sha.lower()) != (base.lower(), head.lower()):
            raise ValueError("PR 上下文与本次 Base 或 Head 不匹配。")

    def brief(self):
        data = self.model_dump()
        for item, limit in [(data, 5000), *((issue, 1400) for issue in data["issues"])]:
            item["truncated"] = len(item["body"]) > limit
            item["body"] = item["body"][:limit]
        return data


def repository_name(profile):
    if profile.config.github_repository:
        return profile.config.github_repository
    origin = git(profile.root, "remote", "get-url", "origin").decode().strip()
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([\w-]+/[\w.-]+)/?", origin, re.I)
    if not match:
        raise ValueError("请在项目配置声明 github_repository。")
    return match[1].removesuffix(".git")


async def fetch_pull(repository, number, base, head):
    """Read public metadata only. The execution path also accepts offline snapshots."""
    if not re.fullmatch(r"[\w-]+/[\w.-]+", repository) or number < 1:
        raise ValueError("GitHub 仓库或 PR 编号无效。")
    async with httpx.AsyncClient(base_url=f"https://api.github.com/repos/{repository}/", timeout=12) as client:
        async def get(path):
            try:
                return (await client.get(path)).raise_for_status().json()
            except (httpx.HTTPError, ValueError) as exc:
                raise RuntimeError("无法读取公开 PR 或 Issue，可使用 --pr-context 指定本地 JSON。") from exc

        raw = await get(f"pulls/{number}")
        pull = PullContext(repository=raw["base"]["repo"]["full_name"], number=raw["number"],
                           title=raw["title"], body=raw.get("body") or "",
                           base_sha=raw["base"]["sha"], head_sha=raw["head"]["sha"])
        pull.check_range(base, head)
        refs = re.findall(r"\b(?:fix(?:es|ed)?|clos(?:e|es|ed)|resolv(?:e|es|ed))\s*:?\s*#(\d+)\b",
                          pull.body, re.I)
        for ref in list(dict.fromkeys(refs))[:5]:
            issue = await get(f"issues/{ref}")
            if "pull_request" not in issue:
                pull.issues.append(IssueContext(number=issue["number"], title=issue["title"],
                                                body=issue.get("body") or ""))
        return pull
