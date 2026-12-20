import asyncio
import base64
import hmac
import os
import subprocess
from pathlib import Path
from time import time

import httpx
import jwt
from pydantic import BaseModel, Field

from agent_platform.projects.config import Commit
from agent_platform.projects.source import commit_at

CHECK_NAME = "OpenSandbox Web Regression"
API = "https://api.github.com"


def valid_signature(secret: str, payload: bytes, signature: str) -> bool:
    expected = b"sha256=" + hmac.digest(secret.encode(), payload, "sha256").hex().encode()
    return hmac.compare_digest(expected, signature.encode())


class Revision(BaseModel):
    sha: Commit


class Pull(BaseModel):
    number: int = Field(gt=0)
    base: Revision
    head: Revision


class Repository(BaseModel):
    full_name: str


class Installation(BaseModel):
    id: int = Field(gt=0)


class PushEvent(BaseModel):
    repository: Repository
    installation: Installation | None = None
    ref: str
    before: Commit
    after: Commit
    created: bool = False
    deleted: bool = False
    forced: bool = False

    def skip_reason(self):
        if not self.ref.startswith("refs/heads/") or not self.ref.removeprefix("refs/heads/"):
            return "not_branch"
        if self.deleted or not self.after.strip("0"):
            return "branch_deleted"
        if self.created or not self.before.strip("0"):
            return "no_base_commit"
        if self.before.lower() == self.after.lower():
            return "unchanged"
        return None


class PullEvent(BaseModel):
    action: str
    repository: Repository
    pull_request: Pull
    installation: Installation


def github_error(response):
    if not response.is_success:
        raise RuntimeError(f"GitHub API returned HTTP {response.status_code} for {response.request.method}.")
    return response.json()


class GitHub:
    def __init__(self, client: httpx.AsyncClient, app_id: str, key_file: Path):
        self.client = client
        self.app_id = app_id
        self.key_file = key_file

    @classmethod
    def configured(cls, client):
        app_id, key_file = os.getenv("GITHUB_APP_ID"), os.getenv("GITHUB_APP_PRIVATE_KEY_FILE")
        if not app_id or not key_file:
            raise RuntimeError("Set GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY_FILE.")
        return cls(client, app_id, Path(key_file))

    async def request(self, method, path, token, **kwargs):
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        response = await self.client.request(method, f"{API}{path}", headers=headers, **kwargs)
        return github_error(response)

    async def token(self, installation, repository):
        now = int(time())
        key = self.key_file.read_bytes()
        try:
            signature = jwt.encode({"iat": now - 30, "exp": now + 540, "iss": self.app_id}, key, algorithm="RS256")
        except (jwt.PyJWTError, ValueError, TypeError) as error:
            raise RuntimeError("GitHub App private key could not sign an installation request.") from error
        data = await self.request("POST", f"/app/installations/{installation}/access_tokens", signature,
                                  json={"repositories": [repository.split("/")[1]],
                                        "permissions": {"checks": "write", "contents": "read"}})
        return data["token"]

    async def publish(self, job: dict):
        metadata = job["github"]
        repository = metadata["repository"]
        token = await self.token(metadata["installation"], repository)
        collection = f"/repos/{repository}/check-runs"
        identifier = str(job["id"])
        check_id = job["check_id"]
        if not check_id:
            check_id = await self.find_check(repository, job["head_sha"], identifier, token)
        status, details = self.check_details(job)
        if check_id:
            if status == "queued":
                return check_id
            return (await self.request("PATCH", f"{collection}/{check_id}", token, json=details))["id"]
        return (await self.request("POST", collection, token, json={**details, "name": CHECK_NAME,
                                   "external_id": identifier, "head_sha": job["head_sha"]}))["id"]

    async def find_check(self, repository, sha, external_id, token):
        page = 1
        while True:
            result = await self.request("GET", f"/repos/{repository}/commits/{sha}/check-runs", token,
                                        params={"check_name": CHECK_NAME, "filter": "all", "per_page": 100, "page": page})
            checks = result["check_runs"]
            for existing in checks:
                if existing.get("external_id") == external_id and str(existing.get("app", {}).get("id")) == self.app_id:
                    return existing["id"]
            if len(checks) < 100:
                return None
            page += 1

    @staticmethod
    def check_details(job):
        status = {"queued": "queued", "running": "in_progress"}.get(job["state"], "completed")
        details = {"status": status}
        public = os.getenv("REGRESSION_PUBLIC_URL", "").rstrip("/")
        if public:
            details["details_url"] = f"{public}/regressions/{job['id']}"
        if status == "completed":
            conclusion = {"passed": "success", "failed": "failure"}.get(job["verdict"], "neutral")
            summary = f"{job['verdict'] or job['state']} · {job['id']}"
            if gate := job.get("gate"):
                conclusion = gate["conclusion"]
                reasons = [" · ".join(str(r[k]) for k in ("action", "reason", "case", "assertion") if r.get(k))
                           for r in gate["reasons"]]
                summary = "\n".join([f"{gate['decision']} · {summary}", *reasons])[:60000]
            elif job["verdict"] == "inconclusive":
                conclusion = "failure"
            if job["state"] in {"cancelled", "failed"}:
                conclusion = {"cancelled": "cancelled", "failed": "failure"}[job["state"]]
            details.update(conclusion=conclusion, output={"title": "OpenSandbox regression result",
                                                          "summary": summary})
        return status, details

    async def ensure_commit(self, root, metadata, label, sha):
        try:
            await asyncio.to_thread(commit_at, root, sha)
            return
        except ValueError:
            pass
        repository = metadata["repository"]
        token = await self.token(metadata["installation"], repository)
        credentials = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        remote = f"https://github.com/{repository}.git"
        env = {**os.environ, "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
               "GIT_CONFIG_VALUE_0": f"Authorization: Basic {credentials}", "GIT_CONFIG_KEY_1": "http.followRedirects",
               "GIT_CONFIG_VALUE_1": "false", "GIT_TERMINAL_PROMPT": "0"}

        def fetch():
            refs = [sha]
            if label == "head" and metadata.get("pull"):
                refs.append(f"refs/pull/{metadata['pull']}/head")
            for ref in refs:
                result = subprocess.run(["git", "-C", str(root), "fetch", "--no-tags", "--no-recurse-submodules",
                                         "--no-write-fetch-head", remote, ref], env=env, capture_output=True, timeout=45)
                if not result.returncode:
                    try:
                        commit_at(root, sha)
                        return
                    except ValueError:
                        pass
            raise ValueError(f"GitHub {label} commit {sha} could not be fetched.")

        await asyncio.to_thread(fetch)
