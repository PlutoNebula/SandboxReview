from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from agent_platform.llm.client import MODEL
from agent_platform.static.grouping import ScanOptions

Batch = Literal["by-language", "by-directory", "none"]
JobState = Literal["queued", "running", "finished", "error", "interrupted", "cancelled"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PathRequest(StrictModel):
    path: str = Field(min_length=1)


class ClassifyRequest(PathRequest):
    batch: Batch = "by-language"
    batch_size: int = Field(default=50, ge=0)


class ReviewRequest(ClassifyRequest):
    diff_file: str | None = Field(default=None, min_length=1, validation_alias=AliasChoices("diff_file", "diff"))
    concurrency: int = Field(default=8, ge=1)
    model: str = Field(default=MODEL, min_length=1)
    exclude: list[str] = Field(default_factory=list)

    def options(self) -> ScanOptions:
        return ScanOptions(self.batch, self.batch_size, self.concurrency, self.model, diff_file=self.diff_file)


class RunFile(PathRequest):
    operation: Literal["run_file"]


class StaticScan(ReviewRequest):
    operation: Literal["static_scan"]
    preview: bool = False


class AppCheck(PathRequest):
    operation: Literal["app_check"]


class FullCheck(ReviewRequest):
    operation: Literal["full_check"]
    scan_path: str = Field(default=".", min_length=1)


class RenderReport(PathRequest):
    operation: Literal["render_report"]


JobRequest = Annotated[RunFile | StaticScan | AppCheck | FullCheck | RenderReport, Field(discriminator="operation")]


class ReportRef(BaseModel):
    path: str
    url: str


class Job(BaseModel):
    id: UUID
    operation: str
    status: JobState
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    outcome: str | None = None
    reports: dict[str, ReportRef] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class FileGroup(BaseModel):
    index: int
    key: str
    files: list[str]


class TextFile(BaseModel):
    path: str
    kind: str
    encoding: str
    size_bytes: int


class BatchInfo(BaseModel):
    strategy: Batch
    size: int


class Classification(BaseModel):
    root: str
    target: str
    batch: BatchInfo
    groups: list[FileGroup]
    text_files: list[TextFile]
    skipped_files: int
