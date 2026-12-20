"""Read compatibility for v1 clients."""
from agent_platform.api.schemas import Job, ReportRef
from agent_platform.persistence.sqlite import JobStore
from agent_platform.workflows.local import LocalQueue as JobWorker

JOB_URL = "/api/v1/jobs"
__all__ = ["JobStore", "JobWorker", "as_job"]


def as_job(row):
    data = dict(row)
    data["reports"] = {
        role: ReportRef(path=path, url=f"{JOB_URL}/{row['id']}/reports/{role}")
        for role, path in row["reports"].items() if role != "replay"
    }
    return Job.model_validate(data)
