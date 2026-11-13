"""Incremental synchronization contracts and package construction."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
import hashlib
import time
from typing import Any, Optional

import requests

from .models import TaskState
from .storage import SQLiteStateStore


@dataclass
class SyncPackage:
    cloud_ack_state_version: int
    current_state_version: int
    event_range: tuple[int, int]
    events: list[dict[str, Any]]
    task_snapshot: dict[str, Any]
    current_ui_summary: Optional[str]
    latest_screenshot_ref: Optional[str]
    completed_milestones: list[str]
    failure_history: list[dict[str, Any]]
    retry_history: dict[str, int]
    action_ledger_delta: list[str]
    unresolved_side_effects: list[str]


@dataclass
class SyncAck:
    accepted_state_version: int
    accepted_event_ids: list[str]
    conflicts: list[dict[str, Any]]
    replan_required: bool
    plan: Optional[dict[str, Any]] = None


class CloudSyncClient(ABC):
    """Replace this interface with the real cloud synchronization transport."""

    @abstractmethod
    def synchronize(self, package: SyncPackage) -> SyncAck:
        raise NotImplementedError


class InMemorySyncClient(CloudSyncClient):
    """Deterministic development implementation; it does not perform cloud planning."""

    def synchronize(self, package: SyncPackage) -> SyncAck:
        return SyncAck(
            accepted_state_version=package.current_state_version,
            accepted_event_ids=[event["event_id"] for event in package.events],
            conflicts=[],
            replan_required=True,
            plan=None,
        )


class HttpCloudSyncClient(CloudSyncClient):
    """HTTP transport for durable device-to-cloud incremental synchronization."""

    def __init__(
        self,
        api_url: str,
        *,
        api_key: Optional[str] = None,
        timeout_seconds: float = 15.0,
        max_retries: int = 3,
        session: Any = requests,
        sleep_fn: Any = time.sleep,
    ):
        self.api_url = api_url
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(1, max_retries)
        self.session = session
        self.sleep_fn = sleep_fn

    def synchronize(self, package: SyncPackage) -> SyncAck:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = asdict(package)
        last_error: Optional[Exception] = None
        delay = 0.5
        for attempt in range(self.max_retries):
            try:
                response = self.session.post(
                    self.api_url,
                    headers=headers,
                    json=payload,
                    timeout=self.timeout_seconds,
                )
                response.raise_for_status()
                body = response.json()
                required = {
                    "accepted_state_version",
                    "accepted_event_ids",
                    "conflicts",
                    "replan_required",
                }
                missing = required - set(body)
                if missing:
                    raise ValueError(f"Sync ACK missing fields: {sorted(missing)}")
                if not isinstance(body["accepted_event_ids"], list):
                    raise ValueError("Sync ACK accepted_event_ids must be a list")
                if not isinstance(body["conflicts"], list):
                    raise ValueError("Sync ACK conflicts must be a list")
                return SyncAck(
                    accepted_state_version=int(body["accepted_state_version"]),
                    accepted_event_ids=[str(x) for x in body["accepted_event_ids"]],
                    conflicts=list(body["conflicts"]),
                    replan_required=bool(body["replan_required"]),
                    plan=body.get("plan"),
                )
            except Exception as exc:
                last_error = exc
                if attempt + 1 < self.max_retries:
                    self.sleep_fn(delay)
                    delay *= 2
        raise RuntimeError(f"Cloud synchronization failed after {self.max_retries} attempts: {last_error}")


class ContextPackager:
    def __init__(self, store: SQLiteStateStore):
        self.store = store

    def build(self, task: TaskState) -> tuple[str, SyncPackage]:
        events = self.store.events_since(task.task_id, task.cloud_ack_state_version)
        start = task.cloud_ack_state_version + 1
        end = task.state_version
        snapshot = task.to_dict()
        sensitive_names = {
            "password", "passcode", "pin", "otp", "token", "secret", "message_body", "content"
        } | {str(x).lower() for x in task.privacy_tags}
        redacted_variables: dict[str, Any] = {}
        for key, value in snapshot.get("key_variables", {}).items():
            if key.lower() in sensitive_names:
                digest = hashlib.sha256(str(value).encode()).hexdigest()
                redacted_variables[key] = {"redacted": True, "sha256": digest}
            else:
                redacted_variables[key] = value
        snapshot["key_variables"] = redacted_variables
        package = SyncPackage(
            cloud_ack_state_version=task.cloud_ack_state_version,
            current_state_version=task.state_version,
            event_range=(start, end),
            events=events,
            task_snapshot=snapshot,
            current_ui_summary=task.ui_semantics,
            latest_screenshot_ref=task.screenshot_ref,
            completed_milestones=list(task.completed_milestones),
            failure_history=list(task.failure_history),
            retry_history={
                "local_retry_count": task.local_retry_count,
                "consecutive_failure_count": task.consecutive_failure_count,
                "no_progress_count": task.no_progress_count,
            },
            action_ledger_delta=list(task.unsynced_action_ids),
            unresolved_side_effects=list(task.unresolved_side_effect_actions),
        )
        batch_id = self.store.save_sync_batch(task.task_id, start, end, asdict(package))
        return batch_id, package
