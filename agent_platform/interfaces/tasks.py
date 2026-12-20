"""v2 task and archive endpoints backed by the local queue."""
from html import escape
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse

from agent_platform.persistence.archive import verify

from agent_platform.persistence.versions import history, version_path
from agent_platform.projects.config import inside
from agent_platform.workflows.contracts import Task
from agent_platform.workflows.dispatch import resolve_task

PREFIX = "/api/v2/tasks"


def public_task(job):
    prefix = f"{PREFIX}/{job['id']}"
    return {
        "id": job["id"], "view": f"{prefix}/view", "mode": job["operation"], "attempt": job["attempt"],
        "state": "failed" if job["status"] == "error" else job["status"],
        "verdict": job["outcome"] if job["outcome"] != "preview" else None,
        "error": job["error"], **job["details"],
        "artifacts": {role: f"{prefix}/reports/{role}" for role in job["reports"]},
    }


def task_routes(workspace: Path, queue):
    router = APIRouter(prefix=PREFIX, tags=["Local tasks"])

    def find(uid):
        job = queue.store.get(uid)
        if not job:
            raise HTTPException(404, "Task not found")
        return job

    def report(uid, role):
        value = find(uid)["reports"].get(role)
        if not value:
            raise HTTPException(404, "Missing report")
        path = inside(workspace, value)
        if not path.is_file() or path.suffix not in (".json", ".md", ".html"):
            raise HTTPException(404, "Missing report")
        return path

    @router.post("", status_code=202)
    async def submit(request: Task, response: Response):
        if not request.headless:
            raise HTTPException(422, "The local API requires headless execution")
        try:
            profile, _ = resolve_task(workspace, request)
        except (ValueError, OSError) as error:
            raise HTTPException(422, str(error)) from error
        if profile:
            request = request.model_copy(update={"project": profile.config.id})
        job = queue.submit(request)
        response.headers["Location"] = f"{PREFIX}/{job['id']}"
        return public_task(job)

    @router.get("/{uid}")
    async def get(uid: UUID):
        return public_task(find(uid))

    @router.post("/{uid}/cancel")
    async def cancel(uid: UUID):
        find(uid)
        return public_task(queue.cancel(uid))

    @router.post("/{uid}/retry", status_code=202)
    async def retry(uid: UUID):
        find(uid)
        try:
            return public_task(queue.retry(uid))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.get("/{uid}/reports/{role}")
    async def download(uid: UUID, role: str):
        path = report(uid, role)
        return FileResponse(path, filename=path.name, headers={"X-Content-Type-Options": "nosniff"})

    @router.get("/{uid}/artifacts/{side}/{name}")
    async def artifact(uid: UUID, side: str, name: str):
        job = find(uid)
        sides = job["details"].get("sides", {})
        if side not in ("single", "base", "head") or side not in sides:
            raise HTTPException(404, "Missing side")
        brief = sides[side]
        root = inside(workspace, f"reports/{job['request'].get('project', '')}/{uid}/{job['attempt']}")
        if job["reports"].get("sandbox") or job["reports"].get("manifest"):
            root = report(uid, "manifest" if "manifest" in job["reports"] else "sandbox").parent
        if name == "evidence.json":
            path = inside(root, f"{side}/evidence.json")
            if not path.is_file():
                raise HTTPException(404, "Missing evidence")
        else:
            entry = brief.get("artifacts", {}).get(name, {})
            if entry.get("status") != "saved" or entry.get("path") != f"artifacts/{name}":
                raise HTTPException(404, "Missing attachment")
            try:
                path = inside(root, f"{side}/{entry['path']}")
                verify(path, entry)
            except (ValueError, OSError) as exc:
                raise HTTPException(409, "Artifact verification failed.") from exc
        return FileResponse(path, filename=path.name, headers={"X-Content-Type-Options": "nosniff"})

    @router.get("/{uid}/view", response_class=HTMLResponse)
    async def view(uid: UUID):
        item = public_task(find(uid))
        prefix = f"{PREFIX}/{uid}"
        rows = ['<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><title>任务归档</title>',
                '<meta name="viewport" content="width=device-width,initial-scale=1">',
                '<style>body{max-width:960px;margin:4vw auto;padding:1rem;font:16px/1.7 system-ui;color:#103331}'
                'a{color:#096b64;margin-right:1em}pre{white-space:pre-wrap;background:#f1f6f5;padding:1rem}'
                'h2{border-top:1px solid #cdd;padding-top:1rem}</style>',
                f'<h1>{escape(item["mode"])} · {escape(item["state"])}</h1>',
                f'<p>{uid} · 第 {item["attempt"]} 次 · {escape(item["verdict"] or "尚无结论")}</p>']
        if gate := item.get("gate"):
            rows.append(f'<p>门禁 {escape(gate["decision"])} · GitHub {escape(gate["conclusion"])} · 执行结果 {escape(item["execution_status"])}</p>')
        if item.get("error"):
            rows.append(f'<p>{escape(item["error"])}</p>')
        for role, href in item["artifacts"].items():
            rows.append(f'<a href="{escape(href)}">{escape(role)}</a>')
        if "markdown" in item["artifacts"]:
            latest = report(uid, "markdown")
            rows.append(f'<h2>最新摘要</h2><pre>{escape(latest.read_text(encoding="utf8"))}</pre><h2>摘要版本</h2>')
            for entry in reversed(history(latest)):
                n = int(entry["version"])
                rows.append(f'<p><a href="{prefix}/summaries/{n}">第 {n} 版</a>'
                            f'{escape(entry["mode"])} · {escape(entry["created_at"])}</p>')
        for side, detail in item.get("sides", {}).items():
            if side not in ("single", "base", "head"):
                continue
            rows.append(f'<h2>{side} · {escape(detail["status"])}</h2>')
            for name in ["evidence.json"] + [k for k, v in detail.get("artifacts", {}).items() if v.get("status") == "saved"]:
                rows.append(f'<a href="{prefix}/artifacts/{side}/{quote(name, safe="")}">{escape(name)}</a>')
        return HTMLResponse("".join(rows) + "</html>", headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    @router.get("/{uid}/summaries")
    async def versions(uid: UUID):
        return history(report(uid, "markdown"))

    @router.get("/{uid}/summaries/{number}")
    async def version(uid: UUID, number: int):
        try:
            path = version_path(report(uid, "markdown"), number)
        except (OSError, ValueError) as exc:
            raise HTTPException(404, "Missing or damaged version") from exc
        return FileResponse(path, filename=path.name)

    return router
