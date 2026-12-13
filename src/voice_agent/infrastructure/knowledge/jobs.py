"""A separate cursor in the existing command database avoids invalidating session approvals."""
from contextlib import contextmanager
import json
import time
from uuid import uuid4

from voice_agent.domain.knowledge.models import KnowledgeEvent


class KnowledgeJobStore:
    """Own bounded job admission, recoverable claims, cancellation fences and typed event receipts."""

    def __init__(self, store, exporter):
        self.store, self.exporter = store, exporter
        self.wake = None
        with store._connection(write=True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS knowledge_jobs (
                    id TEXT PRIMARY KEY, workspace TEXT, session TEXT, created TEXT,
                    status TEXT, spec TEXT, result TEXT);
                CREATE INDEX IF NOT EXISTS knowledge_queue ON knowledge_jobs(status, created);
                CREATE TABLE IF NOT EXISTS knowledge_events (
                    id TEXT PRIMARY KEY, workspace TEXT, job TEXT, stamp TEXT, payload TEXT);
                CREATE INDEX IF NOT EXISTS knowledge_cursor ON knowledge_events(workspace, stamp)
            """)

    def event(self, job, kind, **metrics):
        event = KnowledgeEvent(workspace=job["workspace"], session=job["session"], job=job["id"],
                               kind=kind, metrics=metrics)
        with self.store._connection(write=True) as db:
            db.execute("INSERT INTO knowledge_events VALUES(?,?,?,?,?)",
                       (uuid4().hex, event.workspace, event.job, event.at, event.model_dump_json()))
        exporter = self.exporter()
        if exporter and hasattr(exporter, "knowledge_event"):
            exporter.knowledge_event(event, job.get("turn_started_ns"))
        if self.wake:
            self.wake(event.session)

    def enqueue(self, spec):
        with self.store._connection(write=True) as db:
            row = db.execute("SELECT status FROM knowledge_jobs WHERE id=? AND workspace=?",
                             (spec["id"], spec["workspace"])).fetchone()
            if row:
                return dict(job=spec["id"], status=row["status"])
            if db.execute("SELECT count(*) AS n FROM knowledge_jobs WHERE status IN ('queued','running')"
                          ).fetchone()["n"] >= 32:
                raise ValueError("Knowledge queue full. Retry later.")
            db.execute("INSERT INTO knowledge_jobs VALUES(?,?,?,?,?,?,?)",
                       (spec["id"], spec["workspace"], spec["session"], str(time.time()), "queued",
                        json.dumps(spec), "{}"))
        self.event(spec, "queued")
        return dict(job=spec["id"], status="queued")

    def recover(self):
        with self.store._connection(write=True) as db:
            rows = db.execute("SELECT spec FROM knowledge_jobs WHERE status='running'").fetchall()
            db.execute("UPDATE knowledge_jobs SET status='queued' WHERE status='running'")
        for row in rows:
            self.event(json.loads(row["spec"]), "recovered")

    def claim(self):
        with self.store._connection(write=True) as db:
            row = db.execute("SELECT id,spec FROM knowledge_jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if row:
                job = json.loads(row["spec"])
                # A previous dispatcher may still be returning from a slow provider call.
                # Fence that exact attempt even after the same work has been reclaimed.
                job["attempt"] = uuid4().hex
                db.execute("UPDATE knowledge_jobs SET status='running',spec=? WHERE id=?",
                           (json.dumps(job), row["id"]))
                return job

    def check(self, job):
        with self.store._connection() as db:
            row = db.execute("SELECT status FROM knowledge_jobs WHERE id=? AND spec=?",
                             (job["id"], json.dumps(job))).fetchone()
        if not row or row["status"] != "running":
            raise InterruptedError("Cancelled.")

    def cancel(self, workspace, key):
        with self.store._connection(write=True) as db:
            changed = db.execute("UPDATE knowledge_jobs SET status='cancelled' WHERE workspace=? AND id=? "
                                 "AND status IN ('queued','running')", (workspace, key)).rowcount
            if not changed:
                raise ValueError("No active job with this ID.")
            job = json.loads(db.execute("SELECT spec FROM knowledge_jobs WHERE id=?", (key,)).fetchone()["spec"])
        self.event(job, "cancelled")
        return dict(job=key, status="cancelled")

    @contextmanager
    def finish(self, job, status, result):
        """Serialize the last cancellation check, pointer switch and final receipt."""
        with self.store._connection(write=True) as db:
            if not db.execute("UPDATE knowledge_jobs SET status=?,result=? WHERE id=? AND spec=? AND status='running'",
                              (status, json.dumps(result), job["id"], json.dumps(job))).rowcount:
                raise InterruptedError("Cancelled.")
            yield

    def inspect(self, workspace, key=""):
        where, args = ("workspace=? AND id=?", (workspace, key)) if key else ("workspace=?", (workspace,))
        with self.store._connection() as db:
            rows = db.execute("SELECT id,status,result FROM knowledge_jobs WHERE " + where +
                              " ORDER BY created DESC LIMIT 12", args).fetchall()
            events = db.execute("SELECT payload FROM knowledge_events WHERE " + where.replace("id=?", "job=?") +
                                " ORDER BY stamp DESC LIMIT 32", args).fetchall()
        return dict(jobs=[dict(job=r["id"], status=r["status"], **json.loads(r["result"])) for r in rows],
                    events=[json.loads(r["payload"]) for r in events])
