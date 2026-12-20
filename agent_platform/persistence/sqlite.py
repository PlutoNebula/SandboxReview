"""Local queue. A single API process owns recovery and execution."""
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from agent_platform.paths import API_JOB_DB
from agent_platform.workflows.contracts import Task


def now():
    return datetime.now(timezone.utc).isoformat()


class JobStore:
    def __init__(self, workspace: Path):
        self.workspace = workspace
        self.path = workspace / API_JOB_DB

    @contextmanager
    def database(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def initialize(self):
        """Call once during API startup, never from direct CLI execution."""
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, operation TEXT NOT NULL, request TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
                outcome TEXT, reports TEXT NOT NULL DEFAULT '{}', warnings TEXT NOT NULL DEFAULT '[]', error TEXT
            )""")
            existing = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
            for column, spec in {
                "details": "TEXT NOT NULL DEFAULT '{}'", "delivery": "TEXT", "github": "TEXT",
                "check_id": "INTEGER", "notify_error": "TEXT", "notified": "TEXT",
                "attempt": "INTEGER NOT NULL DEFAULT 0"
            }.items():
                if column not in existing:
                    db.execute(f"ALTER TABLE jobs ADD COLUMN {column} {spec}")
            db.execute("CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(status, created_at, id)")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS jobs_delivery ON jobs(delivery)")
            db.execute("""UPDATE jobs SET status='interrupted',finished_at=?,error='API restarted'
                          WHERE status='running'""", (now(),))

    def add(self, request, *, delivery=None, github=None):
        uid = str(uuid4())
        operation = request.mode if isinstance(request, Task) else request.operation
        with self.database() as db:
            db.execute("""INSERT INTO jobs (id,operation,request,status,created_at,delivery,github)
                          VALUES (?,?,?,'queued',?,?,?) ON CONFLICT(delivery) DO NOTHING""",
                       (uid, operation, request.model_dump_json(), now(), delivery,
                        json.dumps(github) if github else None))
            if delivery:
                uid = db.execute("SELECT id FROM jobs WHERE delivery=?", (delivery,)).fetchone()[0]
        return self.get(uid)

    def get(self, uid):
        with self.database() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (str(uid),)).fetchone()
        if row is None:
            return None
        data = dict(row)
        for name in ("request", "reports", "warnings", "details", "github"):
            if data[name]:
                data[name] = json.loads(data[name])
        return data

    def claim(self):
        with self.database() as db:
            row = db.execute("""UPDATE jobs SET status='running',started_at=?,attempt=attempt+1
                                WHERE id=(SELECT id FROM jobs WHERE status='queued' ORDER BY created_at,id LIMIT 1)
                                RETURNING id""", (now(),)).fetchone()
        return self.get(row[0]) if row else None

    def save_side(self, job, side, brief):
        if side not in {"base", "head", "single"}:
            raise ValueError("Unknown side")
        with self.database() as db:
            db.execute("""UPDATE jobs SET details=json_set(details,?,json(?))
                          WHERE id=? AND attempt=? AND status IN ('running','cancelled')""",
                       (f"$.sides.{side}", json.dumps(brief), job["id"], job["attempt"]))

    def finish(self, job, status, result=None, error=None):
        reports = {role: path.resolve().relative_to(self.workspace).as_posix()
                   for role, path in result.reports.items() if path.is_file()} if result else {}
        details = result.fields() if result else {}
        with self.database() as db:
            return db.execute("""UPDATE jobs SET status=?,finished_at=?,outcome=?,reports=?,warnings=?,error=?,
                                 details=json_patch(details,json(?))
                                 WHERE id=? AND attempt=? AND status='running'""",
                              (status, now(), result.outcome if result else None, json.dumps(reports),
                               json.dumps(result.warnings if result else []), error, json.dumps(details),
                               job["id"], job["attempt"])).rowcount == 1

    def cancel(self, uid):
        with self.database() as db:
            db.execute("""UPDATE jobs SET status='cancelled',finished_at=?
                          WHERE id=? AND status IN ('queued','running')""", (now(), str(uid)))
        return self.get(uid)

    def retry(self, uid):
        with self.database() as db:
            changed = db.execute("""UPDATE jobs SET status='queued',started_at=NULL,finished_at=NULL,error=NULL,
                                    details='{}',reports='{}',warnings='[]',outcome=NULL,notified=NULL
                                    WHERE id=? AND status IN ('interrupted','cancelled','error')""",
                                 (str(uid),)).rowcount
        if not changed:
            raise ValueError("只能手动重试已中断、取消或执行出错的任务。")
        return self.get(uid)

    def regression(self, uid):
        row = self.get(uid)
        if not row or row["operation"] not in ("compare", "push") or row["request"].get("preview"):
            return None
        data = {k: row[k] for k in ("id", "attempt", "created_at", "error", "check_id", "notify_error", "github")}
        data.update({k: row["request"][k] for k in ("project", "base_sha", "head_sha")})
        data.update({key: row["details"][key] for key in (
            "gate", "policy", "execution_status", "coverage", "assertion_counts", "confirmed_failures"
        ) if key in row["details"]})
        return dict(data, state={"error": "failed", "interrupted": "failed"}.get(row["status"], row["status"]),
                    verdict=row["outcome"], cancel_requested=row["status"] == "cancelled",
                    updated_at=row["finished_at"] or row["started_at"] or row["created_at"],
                    sides=row["details"].get("sides", {}))

    def pending_notifications(self):
        with self.database() as db:
            return [row[0] for row in db.execute(
                """SELECT id FROM jobs WHERE github IS NOT NULL
                   AND json_extract(github, '$.installation') IS NOT NULL
                   AND notified IS NOT status ORDER BY created_at""")]

    def notification_result(self, job, check_id=None, error=None):
        with self.database() as db:
            db.execute("""UPDATE jobs SET check_id=coalesce(?,check_id), notify_error=?,
                          notified=CASE WHEN ? IS NULL THEN ? ELSE notified END WHERE id=? AND attempt=?""",
                       (check_id, error, error, job["status"], job["id"], job["attempt"]))
