"""Compatibility adapter for the original jobs API."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pydantic import TypeAdapter

from agent_platform.api.schemas import JobRequest, RenderReport, RunFile
from agent_platform.memory import Memory
from agent_platform.reporting.markdown import render_report
from agent_platform.workflows.contracts import OperationResult, Task
from agent_platform.workflows.dispatch import dispatch
from agent_platform.paths import resolve_workspace_path
from agent_platform.workspace import FileAgent


def review_task(request):
    mode = {"app_check": "dynamic", "full_check": "combined", "static_scan": "static"}[request.operation]
    return Task(mode=mode, project=request.path, **request.model_dump(exclude={"operation", "path"}))


async def execute_job(workspace: Path, request: JobRequest, **options) -> OperationResult:
    target = resolve_workspace_path(workspace, request.path)
    if isinstance(request, RunFile):
        with closing(sqlite3.connect(":memory:")) as connection:
            report, _ = await FileAgent(workspace, Memory(connection)).run_with_report(target)
        return OperationResult(json.loads(report.read_bytes())["status"], {"json": report})
    if isinstance(request, RenderReport):
        report = await render_report(target)
        return OperationResult("generated", {"markdown": report})
    return await dispatch(workspace, review_task(request), **options)

REQUEST = TypeAdapter(JobRequest)


async def execute_legacy(workspace: Path, payload, **options):
    return await execute_job(workspace, REQUEST.validate_python(payload), **options)
