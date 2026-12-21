"""Task inputs and portable results shared by local entry points."""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_platform.llm.client import MODEL
from agent_platform.integrations.pull_context import PullContext
from agent_platform.projects.config import Commit, Identifier
from agent_platform.static.grouping import ScanOptions


class GoalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: Identifier
    goal: str = Field(min_length=1, max_length=240)


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["static", "dynamic", "combined", "compare", "push"]
    project: str = Field(min_length=1)
    headless: bool = True
    scripted: bool = False
    summary_ai: bool = True
    required_goals: list[GoalRequest] = Field(default_factory=list, max_length=10)
    base_sha: Commit | None = None
    head_sha: Commit | None = None
    pr_context: PullContext | None = None
    pr_number: int | None = Field(default=None, gt=0)
    preview: bool = False
    diff_file: str | None = Field(default=None, min_length=1)
    scan_path: str = "."
    batch: Literal["by-language", "by-directory", "none"] = "by-language"
    batch_size: int = Field(default=50, ge=0)
    concurrency: int = Field(default=8, ge=1)
    model: str = MODEL
    exclude: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_mode(self):
        if self.mode in ("compare", "push"):
            if not (self.base_sha and self.head_sha):
                raise ValueError("双版本比较需要完整的 base_sha 和 head_sha。")
            if self.mode == "push" and (not self.base_sha.strip("0") or not self.head_sha.strip("0")):
                raise ValueError("创建或删除引用时没有两个可对照的提交。")
        elif self.base_sha or self.head_sha:
            raise ValueError("SHA 仅适用于 compare 和 push。")
        if self.pr_context or self.pr_number:
            if self.mode != "push" or (self.pr_context and self.pr_number):
                raise ValueError("只有 push 任务接受一种 PR 上下文来源。")
            if self.pr_context:
                self.pr_context.check_range(self.base_sha, self.head_sha)
        if self.mode == "push" and self.scan_path != ".":
            raise ValueError("push 按两个完整提交获取差异，不接受 scan_path。")
        if self.mode not in ("static", "combined", "push") and (self.diff_file or self.exclude or self.scan_path != "."):
            raise ValueError("只有静态、联合或 push 审查接受扫描范围。")
        if self.preview and self.mode not in ("static", "push"):
            raise ValueError("预览适用于静态审查和 push 的变更范围。")
        if self.scripted and self.mode != "dynamic":
            raise ValueError("固定浏览器用例选项仅适用于单版本动态审查。")
        if self.required_goals and (self.mode not in ("combined", "dynamic") or self.scripted):
            raise ValueError("必测目标需要 AI 浏览器验收。")
        if len({goal.id for goal in self.required_goals}) != len(self.required_goals):
            raise ValueError("必测目标 ID 重复。")
        return self

    def options(self):
        return ScanOptions(self.batch, self.batch_size, self.concurrency, self.model, self.diff_file)


@dataclass
class OperationResult:
    outcome: str
    reports: dict[str, Path]
    warnings: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)
    code: int = 0

    def fields(self):
        result = {name: self.data[name] for name in (
            "gate", "policy", "execution_status", "incremental", "coverage", "assertion_counts", "confirmed_failures", "summary_status",
            "cleanup", "stages", "sides", "run_id", "attempt"
        ) if name in self.data}
        result["verdict"] = None if self.outcome == "preview" else self.outcome
        return result
