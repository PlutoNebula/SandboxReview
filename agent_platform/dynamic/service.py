"""Resolve any registered project to the same browser acceptance workflow."""

from dataclasses import dataclass
from pathlib import Path

from agent_platform.paths import BROWSER_REPORT_DIR
from agent_platform.projects.config import find_project, load_project


def project_spec(path: Path, workspace: Path) -> Path:
    profile = find_project(workspace, path)
    if not profile:
        raise ValueError("找不到已注册的项目。请在 projects/<id>/project.json 声明源码目录、启动命令、健康检查和项目说明。")
    return profile.manifest


async def check_app(source: Path, report_dir: Path, sandbox_dir: Path, *,
                    review=None, interactive=False, **options) -> tuple[Path, bool]:
    from agent_platform.workflows.acceptance import acceptance

    workspace = source.parents[2]
    profile = load_project(workspace, source.parent.name)
    archive = None if report_dir == workspace / BROWSER_REPORT_DIR else report_dir
    report, data = await acceptance(workspace, profile, archive_root=archive, review=review, interactive=interactive, **options)
    return report, data["status"] == "passed"


@dataclass(frozen=True)
class AppCheckResult:
    report: Path
    passed: bool
    markdown: Path


async def check_app_with_reports(source: Path, report_dir: Path, sandbox_dir: Path, *, interactive=False) -> AppCheckResult:
    report, passed = await check_app(source, report_dir, sandbox_dir, interactive=interactive)
    return AppCheckResult(report, passed, report.with_name("summary.md"))
