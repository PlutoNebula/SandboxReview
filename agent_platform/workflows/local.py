"""The FastAPI lifespan owns this single consumer. CLI never starts another."""
import asyncio
import logging

import httpx

from agent_platform.execution.context import recover
from agent_platform.integrations.github import GitHub
from agent_platform.workflows.contracts import Task
from agent_platform.workflows.dispatch import dispatch, resolve_task

log = logging.getLogger(__name__)


class LocalQueue:
    def __init__(self, store, legacy_handler=None):
        self.legacy_handler = legacy_handler
        self.closing = False
        self.store = store
        self.ready = asyncio.Event()
        self.running = {}

    def submit(self, request, **kwargs):
        job = self.store.add(request, **kwargs)
        self.ready.set()
        return job

    def cancel(self, uid):
        job = self.store.cancel(uid)
        if task := self.running.get(str(uid)):
            if not task.done() and not getattr(task, "cancelling", lambda: False)():
                task.cancel()
        return job

    def retry(self, uid):
        if str(uid) in self.running:
            raise ValueError("上一次任务仍在回收资源。")
        job = self.store.retry(uid)
        self.ready.set()
        return job

    async def execute(self, job):
        workspace = self.store.workspace
        request = job["request"]

        async def save_side(side, brief):
            self.store.save_side(job, side, brief)

        kwargs = dict(run_id=job["id"], attempt=job["attempt"], on_side=save_side)
        if "mode" not in request:
            return await self.legacy_handler(workspace, request, **kwargs)
        task = Task.model_validate(request)
        metadata = job["github"] or {}
        if task.mode == "push" and metadata:
            kwargs["push_event"] = {key: metadata.get(key) for key in ("repository", "ref", "forced")}
            kwargs["push_event"]["delivery"] = job["delivery"]
        if metadata.get("installation"):
            profile, _ = resolve_task(workspace, task)

            async def fetch(label, revision):
                async with httpx.AsyncClient(timeout=15) as client:
                    await GitHub.configured(client).ensure_commit(profile.root, job["github"], label, revision)

            kwargs["git_provider"] = fetch
        return await dispatch(workspace, task, **kwargs)

    async def serve(self):
        await recover(self.store.workspace / "reports")
        while True:
            self.ready.clear()
            while job := self.store.claim():
                uid = job["id"]
                task = self.running[uid] = asyncio.create_task(self.execute(job))
                try:
                    result = await task
                    self.store.finish(job, "finished", result)
                except asyncio.CancelledError:
                    if self.store.get(uid)["status"] != "cancelled":
                        self.store.finish(job, "interrupted", error="API stopped")
                        raise
                    if self.closing or getattr(asyncio.current_task(), "cancelling", lambda: False)():
                        raise
                except Exception as error:
                    log.exception("Task %s failed", uid)
                    self.store.finish(job, "error", error=str(error) or type(error).__name__)
                finally:
                    self.running.pop(uid, None)
            await self.ready.wait()

    async def notifications(self):
        async with httpx.AsyncClient(timeout=15) as client:
            while True:
                for uid in self.store.pending_notifications():
                    job = self.store.get(uid)
                    try:
                        check = await GitHub.configured(client).publish(self.store.regression(uid))
                        self.store.notification_result(job, check)
                    except (RuntimeError, OSError, ValueError, KeyError, TypeError, httpx.HTTPError) as error:
                        self.store.notification_result(job, error=str(error))
                await asyncio.sleep(3)
