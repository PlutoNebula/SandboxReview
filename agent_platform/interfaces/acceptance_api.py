import json
import os
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from agent_platform.persistence.archive import verify
from agent_platform.integrations.github import PullEvent, PushEvent, valid_signature
from agent_platform.workflows.contracts import Task
from agent_platform.projects.config import Commit, Identifier, catalog, inside, load_project

PREFIX = "/api/v1/regressions"
PAGE = Path(__file__).with_name("templates") / "regressions.html"
MAX_WEBHOOK = 1024 * 1024


class Submission(BaseModel):
    project: Identifier
    base_sha: Commit
    head_sha: Commit


class RegressionJob(Submission):
    id: UUID
    state: Literal["queued", "running", "finished", "failed", "cancelled"]
    verdict: str | None
    attempt: int
    cancel_requested: bool
    created_at: datetime
    updated_at: datetime
    error: str | None
    check_id: int | None
    notify_error: str | None
    sides: dict[str, dict] = Field(default_factory=dict)
    gate: dict | None = None
    policy: dict | None = None
    execution_status: str | None = None
    coverage: dict | None = None
    assertion_counts: dict | None = None
    confirmed_failures: list[str] = Field(default_factory=list)


def regression_routes(workspace: Path, queue):
    router = APIRouter(tags=["Web regression"])

    def enqueue(project, base, head, *, mode="compare", **metadata):
        task = Task(mode=mode, project=project, base_sha=base, head_sha=head)
        row = queue.submit(task, **metadata)
        return queue.store.regression(row["id"])

    async def find(job_id):
        job = queue.store.regression(job_id)
        if job is None:
            raise HTTPException(404, "Regression run not found.")
        return job

    def report_root(job):
        if not job["attempt"]:
            raise HTTPException(404, "Execution has not started.")
        return inside(workspace, f"reports/{job['project']}/{job['id']}/{job['attempt']}")

    def download(root, path):
        local = inside(root, path)
        if not local.is_file():
            raise HTTPException(404, "Report file not found.")
        return FileResponse(local, filename=local.name, headers={"X-Content-Type-Options": "nosniff"})

    @router.get(f"{PREFIX}/projects")
    async def projects():
        return [{"id": project.config.id, "name": project.config.name} for project in catalog(workspace)]

    @router.post(PREFIX, status_code=202)
    async def submit(request: Submission, response: Response) -> RegressionJob:
        try:
            load_project(workspace, request.project)
        except FileNotFoundError as error:
            raise HTTPException(404, "Project not found.") from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        job = enqueue(request.project, request.base_sha, request.head_sha)
        response.headers["Location"] = f"{PREFIX}/{job['id']}"
        return RegressionJob.model_validate(job)

    @router.get(f"{PREFIX}/{{job_id}}")
    async def job_status(job_id: UUID) -> RegressionJob:
        return RegressionJob.model_validate(await find(job_id))

    @router.post(f"{PREFIX}/{{job_id}}/cancel")
    async def cancel(job_id: UUID) -> RegressionJob:
        await find(job_id)
        queue.cancel(job_id)
        return RegressionJob.model_validate(await find(job_id))

    @router.get(f"{PREFIX}/{{job_id}}/report")
    async def report(job_id: UUID):
        path = report_root(await find(job_id)) / "report.json"
        if not path.is_file():
            raise HTTPException(404, "Execution report not found.")
        return json.loads(path.read_bytes())

    @router.get(f"{PREFIX}/{{job_id}}/summary", response_class=FileResponse)
    async def summary(job_id: UUID):
        return download(report_root(await find(job_id)), "summary.md")

    @router.get(f"{PREFIX}/{{job_id}}/artifacts/{{side}}/{{name}}", response_class=FileResponse)
    async def artifact(job_id: UUID, side: Literal["base", "head"], name: str):
        job = await find(job_id)
        root = report_root(job)
        evidence = job["sides"].get(side, {})
        if name == "evidence.json" and evidence:
            return download(root, f"{side}/evidence.json")
        record = evidence.get("artifacts", {}).get(name, {})
        if record.get("status") != "saved":
            raise HTTPException(404, "Artifact not found.")
        try:
            path = inside(root, f"{side}/{record['path']}")
            verify(path, record)
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(409, "Artifact verification failed.") from exc
        return download(root, path)

    @router.post("/api/v1/github/webhook", status_code=202)
    async def webhook(request: Request):
        secret = os.getenv("GITHUB_WEBHOOK_SECRET")
        if not secret:
            raise HTTPException(503, "GitHub webhook is not configured.")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_WEBHOOK:
                raise HTTPException(413, "Webhook payload too large.")
        if not valid_signature(secret, bytes(body), request.headers.get("X-Hub-Signature-256", "")):
            raise HTTPException(401, "Invalid webhook signature.")
        event_type = request.headers.get("X-GitHub-Event")
        if event_type not in ("push", "pull_request"):
            return {"status": "ignored"}
        try:
            delivery = str(UUID(request.headers.get("X-GitHub-Delivery", "")))
            event = (PushEvent if event_type == "push" else PullEvent).model_validate_json(bytes(body))
        except ValueError as error:
            raise HTTPException(422, "Invalid GitHub delivery.") from error
        try:
            profile = next((project for project in catalog(workspace)
                            if project.config.github_repository and
                            project.config.github_repository.casefold() == event.repository.full_name.casefold()), None)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if profile is None:
            return {"status": "ignored"}
        if isinstance(event, PushEvent):
            if reason := event.skip_reason():
                return {"status": "ignored", "reason": reason}
            branch = event.ref.removeprefix("refs/heads/")
            allowed = profile.config.github_push_branches
            if allowed is not None and branch not in allowed:
                return {"status": "ignored", "reason": "branch_not_selected"}
            mode, base, head = "push", event.before, event.after
            origin = {"ref": event.ref, "forced": event.forced}
        else:
            if event.action not in {"opened", "reopened", "synchronize", "ready_for_review"}:
                return {"status": "ignored"}
            mode, base, head = "compare", event.pull_request.base.sha, event.pull_request.head.sha
            origin = {"pull": event.pull_request.number}

        # Plain signed repository webhooks can run against locally available commits.
        github = {"repository": profile.config.github_repository, "event": event_type, **origin}
        if event.installation:
            github["installation"] = event.installation.id
        job = enqueue(profile.config.id, base, head, mode=mode, delivery=delivery, github=github)
        return {"id": job["id"], "base_sha": job["base_sha"], "head_sha": job["head_sha"],
                "state": job["state"], "url": f"/api/v2/tasks/{job['id']}"}

    @router.get("/regressions", response_class=HTMLResponse, include_in_schema=False)
    @router.get("/regressions/{job_id}", response_class=HTMLResponse, include_in_schema=False)
    async def page(job_id: UUID | None = None):
        return PAGE.read_text(encoding="utf-8")

    return router
