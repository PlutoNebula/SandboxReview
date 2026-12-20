import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, FastAPI, HTTPException, Response, status
from fastapi.responses import FileResponse

from agent_platform.api.operations import execute_legacy
from agent_platform.api.jobs import JOB_URL, as_job
from agent_platform.persistence.sqlite import JobStore
from agent_platform.workflows.local import LocalQueue
from agent_platform.api.schemas import (
    AppCheck,
    Classification,
    ClassifyRequest,
    FullCheck,
    Health,
    Job,
    JobRequest,
    ReviewRequest,
)
from agent_platform.file_classification import classify_files
from agent_platform.interfaces.acceptance_api import regression_routes
from agent_platform.interfaces.tasks import task_routes
from agent_platform.projects.config import find_project
from agent_platform.static.grouping import ScanOptions
from agent_platform.paths import resolve_workspace_path


def create_app(workspace: Path) -> FastAPI:
    workspace = workspace.resolve(strict=True)
    if not workspace.is_dir():
        raise ValueError("The workspace must be a directory.")
    store = JobStore(workspace)
    worker = LocalQueue(store, execute_legacy)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        store.initialize()
        worker.closing = False
        app.state.worker = worker
        tasks = [asyncio.create_task(worker.serve()), asyncio.create_task(worker.notifications())]
        try:
            yield
        finally:
            worker.closing = True
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(
        title="Local Agent Platform", version="1.0.0", lifespan=lifespan,
        description="Workspace file classification, static review and OpenSandbox execution.",
    )
    router = APIRouter(prefix="/api/v1")

    def input_path(value: str) -> Path:
        try:
            path = resolve_workspace_path(workspace, value)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if not path.exists():
            raise HTTPException(status_code=404, detail="Workspace path not found.")
        return path

    def find_job(job_id: UUID) -> Job:
        job = store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return as_job(job)

    @router.get("/health", tags=["Service"])
    async def health() -> Health:
        return Health()

    @router.post("/files/classify", tags=["Files"])
    async def classify(request: ClassifyRequest) -> Classification:
        target = input_path(request.path)
        options = ScanOptions(batch=request.batch, batch_size=request.batch_size)
        return Classification.model_validate(await asyncio.to_thread(classify_files, workspace, target, options))

    @router.post("/jobs", status_code=status.HTTP_202_ACCEPTED, tags=["Jobs"])
    async def submit(request: JobRequest, response: Response) -> Job:
        try:
            target = resolve_workspace_path(workspace, request.path)
            registered = isinstance(request, (AppCheck, FullCheck)) and find_project(workspace, target)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if isinstance(request, (AppCheck, FullCheck)) and not registered:
            raise HTTPException(422, "Register the project in projects/<id>/project.json first.")
        if not registered:
            input_path(request.path)
        if isinstance(request, ReviewRequest) and request.diff_file is not None:
            if not input_path(request.diff_file).is_file():
                raise HTTPException(422, "Expected a unified diff file.")
        job = as_job(worker.submit(request))
        response.headers["Location"] = f"{JOB_URL}/{job.id}"
        return job

    @router.get("/jobs/{job_id}", tags=["Jobs"])
    async def job_status(job_id: UUID) -> Job:
        return find_job(job_id)

    @router.get("/jobs/{job_id}/reports/{role}", tags=["Reports"], response_class=FileResponse)
    async def report(job_id: UUID, role: str) -> FileResponse:
        reference = find_job(job_id).reports.get(role)
        if reference is None:
            raise HTTPException(status_code=404, detail="Report not found.")
        path = input_path(reference.path)
        if not path.is_file() or path.suffix.lower() not in {".json", ".md"}:
            raise HTTPException(status_code=404, detail="Report not found.")
        media = "text/markdown" if path.suffix.lower() == ".md" else "application/json"
        return FileResponse(path, media_type=media, filename=path.name)

    app.include_router(router)
    app.include_router(regression_routes(workspace, worker))
    app.include_router(task_routes(workspace, worker))
    return app
