"""Load trusted project configuration separately from the application under test."""

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
Commit = Annotated[str, StringConstraints(pattern=r"^(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})$")]


def relative(value: str) -> str:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or any(ch in value for ch in "\\:\x00"):
        raise ValueError("Expected a relative path inside the project.")
    return value


def local_url(value: str) -> str:
    parts = urlsplit(value)
    if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost"}
            or not parts.port or parts.username is not None):
        raise ValueError("Use an HTTP URL on 127.0.0.1 or localhost with an explicit port.")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Command(StrictModel):
    argv: list[str] = Field(min_length=1)
    cwd: str = "."
    seconds: int = Field(default=90, ge=1, le=600)

    _cwd = field_validator("cwd")(relative)


class Service(Command):
    id: Identifier
    ready: str

    _ready = field_validator("ready")(local_url)


class Step(StrictModel):
    id: Identifier
    action: Literal["goto", "click", "fill", "wait", "text", "response"]
    target: str = Field(min_length=1, max_length=500)
    value: str | int | bool | None = None
    match: Literal["equal", "contains"] = "equal"
    field: str | None = None
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    origin: str | None = None

    @model_validator(mode="after")
    def validate_action(self):
        if self.action == "goto" and (not self.target.startswith("/") or urlsplit(self.target).netloc):
            raise ValueError("Navigation target must be relative to the service origin.")
        if self.action in {"text", "fill"} and not isinstance(self.value, str):
            raise ValueError("Text and fill actions require a string value.")
        if self.action == "response":
            if not self.target.startswith("/") or self.target.startswith("//") or "#" in self.target or not self.field:
                raise ValueError("Response assertions require an origin-relative path and a field.")
        if self.origin is not None:
            if self.action != "response":
                raise ValueError("Only response assertions accept an origin.")
            parts = urlsplit(local_url(self.origin))
            if parts.path not in ("", "/") or parts.query or parts.fragment:
                raise ValueError("Provide the origin without a path, query or fragment.")
        return self


class Case(StrictModel):
    id: Identifier
    title: str
    steps: list[Step] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_steps(self):
        if len({step.id for step in self.steps}) != len(self.steps):
            raise ValueError("Step IDs must be unique within a case.")
        if self.steps[0].action != "goto" or not any(step.action in {"text", "response"} for step in self.steps):
            raise ValueError("A case must start with navigation and contain an assertion.")
        return self


class Suite(StrictModel):
    cases: list[Case] = Field(min_length=1, max_length=40)

    @field_validator("cases")
    @classmethod
    def unique_cases(cls, value):
        if len({case.id for case in value}) != len(value):
            raise ValueError("Case IDs must be unique.")
        return value


class GatePolicy(StrictModel):
    required_gap: Literal["block", "warn"] = "block"
    existing_failure: Literal["block", "warn"] = "warn"


class ImpactPolicy(StrictModel):
    max_depth: int = Field(default=2, ge=1, le=8, strict=True)
    max_callers: int = Field(default=80, ge=1, le=500, strict=True)


class GoalRequest(StrictModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: Identifier
    goal: str = Field(min_length=1, max_length=240)


class ReadPage(StrictModel):
    """Trusted read-only route and a visible marker, never supplied by a PR."""
    path: str = Field(pattern=r"^/[a-zA-Z0-9_./-]*$", max_length=180)
    parameters: list[Identifier] = Field(min_length=1, max_length=12)
    selector: str = Field(min_length=1, max_length=100)
    contains: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def validate_route(self):
        if "//" in self.path or {".", ".."}.intersection(self.path.split("/")):
            raise ValueError("Use a canonical, origin-relative page path.")
        return self


class Project(StrictModel):
    gate: GatePolicy = Field(default_factory=GatePolicy)
    impact: ImpactPolicy = Field(default_factory=ImpactPolicy)
    id: Identifier
    name: str
    repository: str
    image: str = Field(pattern=r"^[^\s]+@sha256:[a-f0-9]{64}$")
    runtime: Literal["python", "node"]
    source: Literal["working_tree", "git"] = "working_tree"
    default: bool = False
    description: str = Field(default="", max_length=12000)
    description_file: str = "README.md"
    github_push_branches: list[str] | None = None
    github_repository: str | None = Field(default=None, pattern=r"^[\w.-]+/[\w.-]+$")
    setup: list[Command] = Field(default_factory=list)
    observe: list[Command] = Field(default_factory=list)
    services: list[Service] = Field(default_factory=list)
    browser_url: str
    suite: str | None = None
    required_goals: list[GoalRequest] = Field(default_factory=list, max_length=10)
    read_pages: list[ReadPage] = Field(default_factory=list, max_length=12)
    max_cases: int = Field(default=4, ge=1, le=10)
    max_steps: int = Field(default=12, ge=2, le=30)
    test_seconds: int = Field(default=240, ge=1, le=300)
    ttl_seconds: int = Field(default=600, ge=120, le=2400)
    seed: int = Field(default=0, ge=0, le=4294967295)

    _paths = field_validator("repository", "description_file")(relative)
    _browser = field_validator("browser_url")(local_url)

    @model_validator(mode="after")
    def validate_services(self):
        for keys in ([g.id for g in self.required_goals], [p.path for p in self.read_pages]):
            if len(set(keys)) != len(keys):
                raise ValueError("Duplicate goal ID or read-only path")
        if not self.services:
            raise ValueError("Declare at least one service.")
        if len({service.id for service in self.services}) != len(self.services):
            raise ValueError("Service IDs must be unique.")
        if self.suite is not None and not relative(self.suite).startswith("tests/"):
            raise ValueError("Test entry points must be in tests/.")
        return self


@dataclass(frozen=True)
class Profile:
    config: Project
    manifest: Path
    root: Path
    suite: Path | None


def inside(root: Path, value: str | Path) -> Path:
    path = (root / value).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Path is outside its declared directory.")
    return path


def load_project(workspace: Path, project_id: str) -> Profile:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", project_id):
        raise ValueError("Invalid project ID.")
    directory = inside(workspace.resolve(), f"projects/{project_id}")
    manifest = inside(directory, "project.json")
    project = Project.model_validate_json(manifest.read_bytes())
    if project.id != project_id:
        raise ValueError("Project ID must match the configuration directory.")
    suite = inside(directory, project.suite) if project.suite else None
    return Profile(project, manifest, inside(workspace.resolve(), project.repository), suite)


def read_suite(data: bytes) -> dict:
    return Suite.model_validate_json(data).model_dump()


def catalog(workspace: Path):
    for manifest in sorted((workspace / "projects").glob("*/project.json")):
        yield load_project(workspace, manifest.parent.name)


def find_project(workspace: Path, path: Path) -> Profile | None:
    workspace = workspace.resolve()
    path = path.resolve()
    configurations = workspace / "projects"
    if path.parent == workspace and not path.exists():
        candidate = configurations / path.name / "project.json"
        if candidate.is_file():
            return load_project(workspace, path.name)
    candidate = path if path.name == "project.json" else path / "project.json"
    if candidate.is_file() and candidate.parent.parent == configurations:
        return load_project(workspace, candidate.parent.name)
    for profile in catalog(workspace):
        if path in {profile.root, inside(profile.root, profile.config.description_file)}:
            return profile
    return None


def default_project(workspace: Path) -> str:
    profiles = list(catalog(workspace))
    selected = [p for p in profiles if p.config.default] or profiles
    if len(selected) != 1:
        raise ValueError("请指定项目 ID，或在一个 project.json 中设置 default 为 true。")
    return selected[0].config.id
