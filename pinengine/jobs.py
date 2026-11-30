import json
import logging
import sqlite3
from threading import Event, Thread
from uuid import UUID, uuid4

from filelock import FileLock, Timeout

from .store import Conflict

ACTIONS = {"tick", "generate", "publish", "regenerate"}


class Jobs:
    def __init__(self, engine):
        self.engine = engine
        self.store = engine.store
        self.lock = FileLock(str(self.store.root / "worker.lock"), timeout=0)
        self.shutdown = Event()
        self.wakeup = Event()
        self.thread = None
        with self.store.connect(write=True) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, action TEXT NOT NULL, target TEXT, state TEXT NOT NULL,
                created TEXT NOT NULL, updated TEXT NOT NULL, result TEXT NOT NULL DEFAULT '{}'
            )""")

    def submit(self, action, job_id=None, target=None):
        if action not in ACTIONS or (action == "regenerate" and not target):
            raise Conflict("Unknown job")
        try:
            job_id = UUID(job_id).hex if job_id else uuid4().hex
        except ValueError:
            raise Conflict("Invalid job identifier") from None
        now = self.engine.now().isoformat()
        with self.store.connect(write=True) as conn:
            existing = conn.execute(
                "SELECT action,target FROM jobs WHERE id=?", (job_id,)
            ).fetchone()
            if existing:
                if (existing["action"], existing["target"]) != (action, target):
                    raise Conflict("Job ID was already used for different work")
                return job_id
            if (
                conn.execute(
                    "SELECT count(*) FROM jobs WHERE state IN ('running','queued')"
                ).fetchone()[0]
                >= 20
            ):
                raise Conflict("The job queue is full")
            conn.execute(
                "INSERT INTO jobs (id,action,target,state,created,updated) VALUES(?,?,?,'queued',?,?)",
                (job_id, action, target, now, now),
            )
        self.wakeup.set()
        return job_id

    def get(self, job_id):
        with self.store.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self.unpack(row) if row else None

    def recent(self):
        with self.store.connect() as conn:
            return [
                self.unpack(row)
                for row in conn.execute(
                    "SELECT * FROM jobs ORDER BY rowid DESC LIMIT 8"
                )
            ]

    @staticmethod
    def unpack(row):
        return {**dict(row), "result": json.loads(row["result"])}

    def start(self):
        self.shutdown.clear()
        self.thread = Thread(target=self.run, daemon=True, name="pin-studio-worker")
        self.thread.start()

    def stop(self):
        self.shutdown.set()
        self.wakeup.set()
        if self.thread:
            self.thread.join(timeout=3)

    def run(self):
        while not self.shutdown.is_set():
            try:
                with self.lock:
                    self.run_owned()
            except Timeout:
                self.shutdown.wait(2)
            except sqlite3.OperationalError:
                logging.getLogger(__name__).warning(
                    "Job worker could not access storage. Retrying."
                )
                self.shutdown.wait(5)

    def run_owned(self):
        # A previous process died holding the OS lock. Ticks and daily generation can resume.
        # Claimed publications have their own reconciliation gate. Regeneration may have committed.
        self.engine.recover_publications()
        now = self.engine.now().isoformat()
        with self.store.connect(write=True) as conn:
            conn.execute(
                """UPDATE jobs SET state='failed',updated=?,result=?
                         WHERE state='running' AND action IN ('regenerate','publish')""",
                (
                    now,
                    json.dumps(
                        {
                            "message": "Interrupted. Review the queue and delivery status."
                        }
                    ),
                ),
            )
            conn.execute(
                "UPDATE jobs SET state='queued',updated=? WHERE state='running'", (now,)
            )
        while not self.shutdown.is_set():
            if not self.work_one():
                self.wakeup.wait(1)
                self.wakeup.clear()

    def work_one(self):
        now = self.engine.now().isoformat()
        with self.store.connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1"
            ).fetchone()
            if not row:
                return False
            conn.execute(
                "UPDATE jobs SET state='running',updated=? WHERE id=?", (now, row["id"])
            )
        try:
            if row["action"] == "tick":
                result = self.engine.tick()
            elif row["action"] == "publish":
                result = self.engine.publish(force=True)
            else:
                result = {
                    "generated": len(self.engine.generate(replacement=row["target"]))
                }
            state = "complete"
        except Conflict as exc:
            result, state = {"message": str(exc)}, "failed"
        except Exception:
            result, state = (
                {
                    "message": "Job interrupted by an internal error. Check service availability and data storage."
                },
                "failed",
            )
        now = self.engine.now().isoformat()
        with self.store.connect(write=True) as conn:
            conn.execute(
                "UPDATE jobs SET state=?,updated=?,result=? WHERE id=?",
                (state, now, json.dumps(result), row["id"]),
            )
            if state == "failed":
                self.store.event(now, "error", result["message"], row["target"], conn)
        return True
