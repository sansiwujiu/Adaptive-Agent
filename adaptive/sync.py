"""Incremental synchronization contracts and package construction."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from dataclasses import asdict, dataclass
import hashlib
import time
from typing import Any, Optional
from uuid import uuid4

import requests

from rpc_runtime.async_client import AsyncRPCClient
from rpc_runtime.protocol import MAX_REQUEST_BUDGET, RPCMethodError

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
    batch_id: str | None = None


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

    async def synchronize_async(self, package: SyncPackage) -> SyncAck:
        return await asyncio.to_thread(self.synchronize, package)


def _decode_sync_ack(body: Any) -> SyncAck:
    if not isinstance(body, dict) or (
        type(body.get("accepted_state_version")) is not int
        or not isinstance(body.get("accepted_event_ids"), list)
        or not all(isinstance(item, str) for item in body["accepted_event_ids"])
        or not isinstance(body.get("conflicts"), list)
        or type(body.get("replan_required")) is not bool
    ):
        raise ValueError("Invalid cloud sync ACK")
    return SyncAck(
        accepted_state_version=body["accepted_state_version"],
        accepted_event_ids=body["accepted_event_ids"],
        conflicts=body["conflicts"],
        replan_required=body["replan_required"],
        plan=body.get("plan"),
    )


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
                return _decode_sync_ack(response.json())
            except Exception as exc:
                last_error = exc
                if attempt + 1 < self.max_retries:
                    self.sleep_fn(delay)
                    delay *= 2
        raise RuntimeError(f"Cloud synchronization failed after {self.max_retries} attempts: {last_error}")


class RPCCloudSyncClient(CloudSyncClient):
    def __init__(self, client: AsyncRPCClient, *, api_key: str | None, max_retries: int = 3):
        self.client = client
        self.api_key = api_key
        self.max_retries = max(1, max_retries)

    def synchronize(self, package: SyncPackage) -> SyncAck:
        return asyncio.run(self.synchronize_async(package))

    async def synchronize_async(self, package: SyncPackage) -> SyncAck:
        payload = asdict(package)
        batch_id = package.batch_id or str(uuid4())
        payload["batch_id"] = batch_id
        params = {"package": payload, "api_key": self.api_key}
        for attempt in range(self.max_retries):
            try:
                result = await self.client.call(
                    "state.sync",
                    params,
                    request_id=batch_id,
                    server_budget=min(self.client.timeout, MAX_REQUEST_BUDGET),
                )
            except (OSError, asyncio.IncompleteReadError, RPCMethodError) as exc:
                retryable = not isinstance(exc, RPCMethodError) or exc.code in {
                    "SERVER_OVERLOADED", "DEADLINE_EXCEEDED",
                }
                if not retryable or attempt + 1 == self.max_retries:
                    raise
                await asyncio.sleep(0.5 * (2 ** attempt))
            else:
                return _decode_sync_ack(result)
        raise AssertionError("At least one sync attempt is required")


class ContextPackager:
    def __init__(self, store: SQLiteStateStore):
        self.store = store

    def build(self, task: TaskState) -> tuple[str, SyncPackage]:
        start = task.cloud_ack_state_version + 1
        pending = self.store.pending_sync_batch(task.task_id, start)
        if pending is not None:
            batch_id, payload = pending
            payload["batch_id"] = batch_id
            payload["event_range"] = tuple(payload["event_range"])
            return batch_id, SyncPackage(**payload)

        events = self.store.events_since(task.task_id, task.cloud_ack_state_version)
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
        package.batch_id = batch_id
        return batch_id, package
