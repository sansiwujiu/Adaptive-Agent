"""SQLite persistence for TaskState, events, checkpoints and action records."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterator, Optional
from uuid import uuid4

from .models import ActionRecord, ActionStatus, TaskState, utc_now


_ALLOWED_ACTION_TRANSITIONS = {
    ActionStatus.INTENDED: {ActionStatus.ISSUED, ActionStatus.CANCELLED},
    ActionStatus.ISSUED: {ActionStatus.CONFIRMED, ActionStatus.FAILED, ActionStatus.UNKNOWN},
    ActionStatus.UNKNOWN: {ActionStatus.CONFIRMED, ActionStatus.FAILED, ActionStatus.UNKNOWN},
    ActionStatus.CONFIRMED: {ActionStatus.COMPENSATED},
    ActionStatus.FAILED: set(),
    ActionStatus.CANCELLED: set(),
    ActionStatus.COMPENSATED: set(),
}


class SQLiteStateStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self.connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS task_states (
                    task_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    state_version INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS state_events (
                    event_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    state_version INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(task_id, state_version)
                );
                CREATE TABLE IF NOT EXISTS checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    state_version INTEGER NOT NULL,
                    safe INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS action_ledger (
                    action_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    semantic_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    record_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ledger_semantic
                    ON action_ledger(task_id, semantic_key, status);
                CREATE TABLE IF NOT EXISTS action_traces (
                    trace_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    step_id TEXT,
                    trace_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sync_outbox (
                    batch_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    from_version INTEGER NOT NULL,
                    to_version INTEGER NOT NULL,
                    package_json TEXT NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )

    def create_task(self, task: TaskState) -> TaskState:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO task_states VALUES (?, ?, ?, ?, ?)",
                (task.task_id, task.session_id, task.state_version, json.dumps(task.to_dict(), ensure_ascii=False), task.updated_at),
            )
        return task

    def load_task(self, task_id: str) -> TaskState:
        with self.connection() as conn:
            row = conn.execute("SELECT snapshot_json FROM task_states WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown task_id: {task_id}")
        return TaskState.from_dict(json.loads(row["snapshot_json"]))

    def _write_event(
        self,
        conn: sqlite3.Connection,
        task: TaskState,
        event_type: str,
        payload: dict[str, Any],
    ) -> str:
        task.state_version += 1
        task.updated_at = utc_now()
        event_id = str(uuid4())
        task.pending_event_ids.append(event_id)
        conn.execute(
            "INSERT INTO state_events VALUES (?, ?, ?, ?, ?, ?)",
            (event_id, task.task_id, task.state_version, event_type, json.dumps(payload, ensure_ascii=False), task.updated_at),
        )
        conn.execute(
            "UPDATE task_states SET state_version=?, snapshot_json=?, updated_at=? WHERE task_id=?",
            (task.state_version, json.dumps(task.to_dict(), ensure_ascii=False), task.updated_at, task.task_id),
        )
        return event_id

    def transition(self, task: TaskState, event_type: str, payload: Optional[dict[str, Any]] = None) -> str:
        with self.transaction() as conn:
            return self._write_event(conn, task, event_type, payload or {})

    def append_action_trace(self, task_id: str, step_id: Optional[str], trace: dict[str, Any]) -> str:
        trace_id = trace.get("trace_id") or str(uuid4())
        trace = dict(trace, trace_id=trace_id, task_id=task_id, step_id=step_id)
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO action_traces VALUES (?, ?, ?, ?, ?)",
                (trace_id, task_id, step_id, json.dumps(trace, ensure_ascii=False), utc_now()),
            )
        return trace_id

    def create_action_record(self, task: TaskState, record: ActionRecord) -> None:
        if not record.ledger_required or record.status != ActionStatus.INTENDED:
            raise ValueError("Ledger admission requires ledger_required=true and INTENDED status")
        with self.transaction() as conn:
            event_id = self._write_event(conn, task, "ACTION_INTENDED", {"action_id": record.action_id})
            record.state_version = task.state_version
            record.updated_at = task.updated_at
            conn.execute(
                "INSERT INTO action_ledger VALUES (?, ?, ?, ?, ?, ?)",
                (record.action_id, record.task_id, record.semantic_key, record.status.value, json.dumps(asdict(record), ensure_ascii=False), record.updated_at),
            )
            if record.action_id not in task.unsynced_action_ids:
                task.unsynced_action_ids.append(record.action_id)
                conn.execute(
                    "UPDATE task_states SET snapshot_json=? WHERE task_id=?",
                    (json.dumps(task.to_dict(), ensure_ascii=False), task.task_id),
                )

    def get_action_record(self, action_id: str) -> ActionRecord:
        with self.connection() as conn:
            row = conn.execute("SELECT record_json FROM action_ledger WHERE action_id=?", (action_id,)).fetchone()
        if row is None:
            raise KeyError(action_id)
        return ActionRecord.from_dict(json.loads(row["record_json"]))

    def find_equivalent_actions(self, task_id: str, semantic_key: str) -> list[ActionRecord]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT record_json FROM action_ledger WHERE task_id=? AND semantic_key=?",
                (task_id, semantic_key),
            ).fetchall()
        return [ActionRecord.from_dict(json.loads(row["record_json"])) for row in rows]

    def transition_action(
        self,
        task: TaskState,
        action_id: str,
        status: ActionStatus,
        evidence: Optional[dict[str, Any]] = None,
    ) -> ActionRecord:
        record = self.get_action_record(action_id)
        if status not in _ALLOWED_ACTION_TRANSITIONS[record.status]:
            raise ValueError(f"Invalid Action Ledger transition: {record.status} -> {status}")
        record.status = status
        record.updated_at = utc_now()
        if status == ActionStatus.ISSUED:
            record.issued_at = record.updated_at
            record.execution_evidence = evidence
        elif status in {ActionStatus.CONFIRMED, ActionStatus.FAILED, ActionStatus.UNKNOWN}:
            record.verification_evidence = evidence
            if status == ActionStatus.CONFIRMED:
                record.confirmed_at = record.updated_at
        event_type = f"ACTION_{status.value}"
        with self.transaction() as conn:
            self._write_event(conn, task, event_type, {"action_id": action_id, "evidence": evidence or {}})
            record.state_version = task.state_version
            conn.execute(
                "UPDATE action_ledger SET status=?, record_json=?, updated_at=? WHERE action_id=?",
                (status.value, json.dumps(asdict(record), ensure_ascii=False), record.updated_at, action_id),
            )
        return record

    def create_checkpoint(self, task: TaskState, safe: bool) -> str:
        checkpoint_id = str(uuid4())
        task.latest_checkpoint_id = checkpoint_id
        task.checkpoint_safe = safe
        task.checkpoint_created_at = utc_now()
        with self.transaction() as conn:
            self._write_event(conn, task, "CHECKPOINT_CREATED", {"checkpoint_id": checkpoint_id, "safe": safe})
            task.checkpoint_state_version = task.state_version
            task.checkpoint_ref = f"sqlite://checkpoints/{checkpoint_id}"
            snapshot = task.to_dict()
            conn.execute(
                "INSERT INTO checkpoints VALUES (?, ?, ?, ?, ?, ?)",
                (checkpoint_id, task.task_id, task.state_version, int(safe), json.dumps(snapshot, ensure_ascii=False), task.checkpoint_created_at),
            )
            conn.execute(
                "UPDATE task_states SET snapshot_json=? WHERE task_id=?",
                (json.dumps(snapshot, ensure_ascii=False), task.task_id),
            )
        return checkpoint_id

    def events_since(self, task_id: str, state_version: int) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM state_events WHERE task_id=? AND state_version>? ORDER BY state_version",
                (task_id, state_version),
            ).fetchall()
        return [
            {
                "event_id": row["event_id"],
                "state_version": row["state_version"],
                "event_type": row["event_type"],
                "payload": json.loads(row["payload_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def save_sync_batch(self, task_id: str, start: int, end: int, package: dict[str, Any]) -> str:
        batch_id = str(uuid4())
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO sync_outbox VALUES (?, ?, ?, ?, ?, 0, ?)",
                (batch_id, task_id, start, end, json.dumps(package, ensure_ascii=False), utc_now()),
            )
        return batch_id

    def pending_sync_batch(self, task_id: str, start: int) -> tuple[str, dict[str, Any]] | None:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT batch_id, package_json FROM sync_outbox
                WHERE task_id=? AND from_version=? AND acknowledged=0
                ORDER BY to_version, created_at, rowid LIMIT 1
                """,
                (task_id, start),
            ).fetchone()
        if row is None:
            return None
        return row["batch_id"], json.loads(row["package_json"])

    def acknowledge_sync_batch(self, batch_id: str, task: TaskState) -> None:
        with self.transaction() as conn:
            update = conn.execute(
                "UPDATE sync_outbox SET acknowledged=1 WHERE batch_id=? AND task_id=? AND acknowledged=0",
                (batch_id, task.task_id),
            )
            if update.rowcount != 1:
                raise ValueError("Sync batch is missing or already acknowledged")
            self._write_event(conn, task, "SYNC_ACKNOWLEDGED", {"batch_id": batch_id})
