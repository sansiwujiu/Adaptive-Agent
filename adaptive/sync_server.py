"""Durable HTTP server for Adaptive-Agent state synchronization."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from typing import Any

if __package__:
    from .sync_auth import SYNC_API_KEY_ENV, get_sync_api_key
else:
    from sync_auth import SYNC_API_KEY_ENV, get_sync_api_key


class SyncRepository:
    def __init__(self, database_path: str | Path):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = Lock()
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
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def accept(self, package: dict[str, Any]) -> dict[str, Any]:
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
        task_id = str(snapshot.get("task_id") or "")
        if not task_id:
            raise ValueError("Sync package task_snapshot.task_id is required")
        current = int(package["current_state_version"])
        prior_ack = int(package["cloud_ack_state_version"])
        events = list(package["events"])
        event_ids = [str(event.get("event_id") or "") for event in events]
        if any(not event_id for event_id in event_ids):
            raise ValueError("Every synchronized event must contain event_id")

        with self.lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT accepted_state_version FROM synchronized_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            server_version = int(row["accepted_state_version"]) if row else 0
            if row and prior_ack != server_version:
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
            if current < server_version:
                return {
                    "accepted_state_version": server_version,
                    "accepted_event_ids": [],
                    "conflicts": [{"type": "STALE_DEVICE_STATE"}],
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
            conn.commit()
        return {
            "accepted_state_version": current,
            "accepted_event_ids": event_ids,
            "conflicts": [],
            "replan_required": True,
            "plan": None,
        }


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
