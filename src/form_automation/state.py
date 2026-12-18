import json
from contextlib import contextmanager
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from .safety import SafetyError


class StateStore:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "state.sqlite3"
        with self.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS task_state (
                run_id TEXT NOT NULL, task_id TEXT NOT NULL, status TEXT NOT NULL,
                updated TEXT NOT NULL, payload TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY(run_id, task_id));
            CREATE TABLE IF NOT EXISTS submissions (
                receipt TEXT PRIMARY KEY, status TEXT NOT NULL, attempts INTEGER NOT NULL,
                updated TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS submission_attempts (
                receipt TEXT NOT NULL, attempt INTEGER NOT NULL, run_id TEXT,
                status TEXT NOT NULL, updated TEXT NOT NULL,
                PRIMARY KEY(receipt, attempt));
            """)

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=15)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def set(self, run_id: str, task_id: str, status: str, payload: dict | None = None):
        from .reporting import redact
        with self.connect() as db:
            db.execute("INSERT INTO task_state VALUES (?,?,?,?,?) ON CONFLICT(run_id,task_id) DO UPDATE SET status=excluded.status, updated=excluded.updated, payload=excluded.payload",
                       (run_id, task_id, status, datetime.now(timezone.utc).isoformat(), json.dumps(redact(payload or {}), ensure_ascii=False)))

    def list(self, run_id: str | None = None) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT run_id,task_id,status,updated,payload FROM task_state" + (" WHERE run_id=?" if run_id else "") + " ORDER BY updated DESC", (run_id,) if run_id else ()).fetchall()
        return [dict(zip(("run", "task", "status", "updated", "details"), (r[0], r[1], r[2], r[3], json.loads(r[4])))) for r in rows]

    def submission_status(self, receipt: str) -> str | None:
        with self.connect() as db:
            row = db.execute("SELECT status FROM submissions WHERE receipt=?", (receipt,)).fetchone()
        return row[0] if row else None

    def claim_submission(self, receipt: str, allow_repeat: bool, repeat_after_unknown: bool = False,
                         *, run_id: str | None = None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT status,attempts,updated FROM submissions WHERE receipt=?", (receipt,)).fetchone()
            if prior and (
                (prior[0] == "success" and not allow_repeat)
                or (prior[0] not in ("success", "rejected") and not repeat_after_unknown)
            ):
                raise SafetyError("Prior submission exists or outcome is uncertain; manual reconciliation required")
            attempts = prior[1] + 1 if prior else 1
            if prior:
                db.execute("INSERT OR IGNORE INTO submission_attempts VALUES (?,?,NULL,?,?)",
                           (receipt, prior[1], prior[0], prior[2]))
            now = datetime.now(timezone.utc).isoformat()
            db.execute("INSERT INTO submissions VALUES (?,?,?,?) ON CONFLICT(receipt) DO UPDATE SET status=excluded.status, attempts=excluded.attempts, updated=excluded.updated",
                       (receipt, "pending", attempts, now))
            db.execute("INSERT INTO submission_attempts VALUES (?,?,?,?,?)",
                       (receipt, attempts, run_id, "pending", now))

    def submission_outcome(self, receipt: str, outcome: str):
        with self.connect() as db:
            now = datetime.now(timezone.utc).isoformat()
            db.execute("UPDATE submissions SET status=?,updated=? WHERE receipt=?", (outcome, now, receipt))
            db.execute("UPDATE submission_attempts SET status=?,updated=? WHERE receipt=? AND attempt="
                       "(SELECT attempts FROM submissions WHERE receipt=?)",
                       (outcome, now, receipt, receipt))

    def reconcile(self, receipt: str, outcome: str):
        if outcome not in ("success", "not_submitted"):
            raise ValueError("Use success or not_submitted after manual verification")
        with self.connect() as db:
            db.execute("UPDATE submissions SET status=?,updated=? WHERE receipt=?",
                       ("rejected" if outcome == "not_submitted" else "success",
                        datetime.now(timezone.utc).isoformat(), receipt))
