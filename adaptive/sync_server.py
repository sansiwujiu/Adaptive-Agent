"""Durable state synchronization repository and HTTP endpoint."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

if __package__:
    from .sync_auth import SYNC_API_KEY_ENV, get_sync_api_key
else:
    from sync_auth import SYNC_API_KEY_ENV, get_sync_api_key


class SyncRepository:
    def __init__(self, database_path: str | Path):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS synchronized_tasks (
                    task_id TEXT PRIMARY KEY,
                    accepted_state_version INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS synchronized_events (
                    task_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    event_json TEXT NOT NULL,
                    PRIMARY KEY (task_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS synchronized_batches (
                    task_id TEXT NOT NULL,
                    batch_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    ack_json TEXT NOT NULL,
                    PRIMARY KEY (task_id, batch_id)
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def accept(
        self, package: dict[str, Any], *, check: Callable[[], None] | None = None
    ) -> dict[str, Any]:
        required = {
            "cloud_ack_state_version",
            "current_state_version",
            "event_range",
            "events",
            "task_snapshot",
        }
        missing = required - set(package)
        if missing:
            raise ValueError(f"Sync package missing fields: {sorted(missing)}")
        snapshot = package["task_snapshot"]
        if not isinstance(snapshot, dict):
            raise ValueError("Sync package task_snapshot must be an object")
        task_id = str(snapshot.get("task_id") or "")
        if not task_id:
            raise ValueError("Sync package task_snapshot.task_id is required")
        current = int(package["current_state_version"])
        prior_ack = int(package["cloud_ack_state_version"])
        events = package["events"]
        if not isinstance(events, list) or not all(isinstance(event, dict) for event in events):
            raise ValueError("Sync package events must be an array of objects")
        event_ids = [str(event.get("event_id") or "") for event in events]
        if any(not event_id for event_id in event_ids) or len(set(event_ids)) != len(event_ids):
            raise ValueError("Sync package event IDs must be unique and nonempty")
        if prior_ack < 0 or current < prior_ack:
            raise ValueError("Invalid synchronization version range")
        event_range = package["event_range"]
        if (
            not isinstance(event_range, (list, tuple))
            or tuple(event_range) != (prior_ack + 1, current)
            or len(events) != current - prior_ack
            or any(event.get("state_version") != version for version, event in enumerate(events, prior_ack + 1))
        ):
            raise ValueError("Sync package must contain every version in event_range")
        encoded = json.dumps(
            package, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        fingerprint = hashlib.sha256(encoded).hexdigest()
        batch_id = package.get("batch_id")
        if batch_id is None:
            # Older HTTP clients identify a retransmission by its exact contents.
            batch_id = f"sha256:{fingerprint}"
        elif not isinstance(batch_id, str) or not batch_id or len(batch_id) > 128:
            raise ValueError("Invalid sync batch_id")

        with closing(self._connect()) as conn, conn:
            # Serialize the replay lookup with writes even across HTTP/RPC processes.
            conn.execute("BEGIN IMMEDIATE")
            if check is not None:
                check()
            row = conn.execute(
                "SELECT accepted_state_version FROM synchronized_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            server_version = int(row["accepted_state_version"]) if row else 0
            replay = conn.execute(
                "SELECT fingerprint, ack_json FROM synchronized_batches WHERE task_id = ? AND batch_id = ?",
                (task_id, batch_id),
            ).fetchone()
            if replay is not None:
                if replay["fingerprint"] == fingerprint:
                    return json.loads(replay["ack_json"])
                return {
                    "accepted_state_version": server_version,
                    "accepted_event_ids": [],
                    "conflicts": [{"type": "BATCH_ID_CONFLICT"}],
                    "replan_required": True,
                    "plan": None,
                }
            if prior_ack != server_version:
                return {
                    "accepted_state_version": server_version,
                    "accepted_event_ids": [],
                    "conflicts": [{
                        "type": "ACK_VERSION_MISMATCH",
                        "device_cloud_ack_state_version": prior_ack,
                        "server_state_version": server_version,
                    }],
                    "replan_required": True,
                    "plan": None,
                }
            for event, event_id in zip(events, event_ids):
                conn.execute(
                    "INSERT OR IGNORE INTO synchronized_events(task_id, event_id, event_json) VALUES (?, ?, ?)",
                    (task_id, event_id, json.dumps(event, ensure_ascii=False)),
                )
            conn.execute(
                """
                INSERT INTO synchronized_tasks(task_id, accepted_state_version, snapshot_json)
                VALUES (?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    accepted_state_version = excluded.accepted_state_version,
                    snapshot_json = excluded.snapshot_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (task_id, current, json.dumps(snapshot, ensure_ascii=False)),
            )
            ack = {
                "accepted_state_version": current,
                "accepted_event_ids": event_ids,
                "conflicts": [],
                "replan_required": True,
                "plan": None,
            }
            conn.execute(
                "INSERT INTO synchronized_batches(task_id, batch_id, fingerprint, ack_json) VALUES (?, ?, ?, ?)",
                (task_id, batch_id, fingerprint, json.dumps(ack)),
            )
            if check is not None:
                check()
        return ack


def make_handler(repository: SyncRepository, api_key: str | None):
    class SyncHandler(BaseHTTPRequestHandler):
        def _json(self, status: int, value: dict[str, Any]) -> None:
            body = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._json(200, {"status": "ok"})
            else:
                self._json(404, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/v1/sync":
                self._json(404, {"error": "not_found"})
                return
            if api_key and self.headers.get("Authorization") != f"Bearer {api_key}":
                self._json(401, {"error": "unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                package = json.loads(self.rfile.read(length).decode("utf-8"))
                self._json(200, repository.accept(package))
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"sync-server {self.address_string()} {fmt % args}")

    return SyncHandler


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8804)
    parser.add_argument("--database", default="data/cloud_sync.sqlite3")
    parser.add_argument("--api-key-env", default=SYNC_API_KEY_ENV)
    args = parser.parse_args()
    api_key = get_sync_api_key(args.api_key_env)
    server = ThreadingHTTPServer(
        (args.host, args.port),
        make_handler(SyncRepository(args.database), api_key),
    )
    print(f"Adaptive-Agent sync server listening on http://{args.host}:{args.port}/v1/sync")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
