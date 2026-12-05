"""State-machine authority for planning control and safe execution."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional, TypeVar

from .models import (
    Controller,
    NetworkState,
    NetworkStatus,
    OrchestratorState,
    StepStatus,
    TaskState,
    TaskStatus,
    utc_now,
)
from .storage import SQLiteStateStore
from .sync import CloudSyncClient, ContextPackager, SyncAck
from .whitelist import TaskWhitelist, WhitelistDecision
from .planners import CloudPlanValidator
from .models import CloudPlan

_PlanResult = TypeVar("_PlanResult")


@dataclass
class AdmissionResult:
    allowed: bool
    reasons: list[str]
    whitelist: Optional[WhitelistDecision] = None


class AdaptiveOrchestrator:
    """The only module allowed to change orchestration state."""

    def __init__(
        self,
        store: SQLiteStateStore,
        whitelist: TaskWhitelist,
        *,
        max_local_retries: int = 2,
        max_no_progress: int = 2,
    ):
        self.store = store
        self.whitelist = whitelist
        self.max_local_retries = max_local_retries
        self.max_no_progress = max_no_progress

    @staticmethod
    def valid_cached_step(task: TaskState, preconditions_met: bool) -> bool:
        step = task.current_step
        return bool(
            step
            and step.status in {StepStatus.PENDING, StepStatus.ACTIVE}
            and step.offline_allowed
            and preconditions_met
            and task.plan_status != "INVALID"
        )

    def local_admission(
        self,
        task: TaskState,
        network: NetworkState,
        *,
        task_type: str,
        ui_observable: bool,
        needs_new_plan: bool,
        cached_step_available: bool,
        cloud_planning_unavailable: bool,
    ) -> AdmissionResult:
        decision = self.whitelist.evaluate(task_type, task.normalized_goal, task.key_variables)
        reasons: list[str] = []
        if network.status != NetworkStatus.OFFLINE and not cloud_planning_unavailable:
            reasons.append("CLOUD_NOT_UNAVAILABLE")
        if not needs_new_plan or cached_step_available:
            reasons.append("NEW_LOCAL_PLAN_NOT_NEEDED")
        if not decision.allowed:
            reasons.append(decision.reason)
        if not ui_observable:
            reasons.append("UI_NOT_OBSERVABLE")
        if not task.checkpoint_safe or task.checkpoint_state_version != task.state_version:
            reasons.append("SAFE_CHECKPOINT_REQUIRED")
        if task.unresolved_side_effect_actions:
            reasons.append("UNRESOLVED_SIDE_EFFECT")
        if task.local_retry_count >= self.max_local_retries:
            reasons.append("LOCAL_RETRY_BUDGET_EXHAUSTED")
        if task.no_progress_count >= self.max_no_progress:
            reasons.append("NO_PROGRESS_BUDGET_EXHAUSTED")
        return AdmissionResult(not reasons, reasons, decision)

    def _persist_control_transition(self, task: TaskState, event_type: str, payload: dict) -> None:
        self.store.transition(task, event_type, payload)

    def enter_safe_wait(
        self,
        task: TaskState,
        reasons: list[str],
        resume_conditions: list[str],
    ) -> None:
        task.orchestrator_state = OrchestratorState.SAFE_WAIT
        task.task_status = TaskStatus.WAITING
        task.current_controller = Controller.NONE
        task.wait_reasons = list(dict.fromkeys(reasons))
        task.resume_conditions = list(dict.fromkeys(resume_conditions))
        task.blocked_reason = ";".join(task.wait_reasons)
        self._persist_control_transition(
            task,
            "SAFE_WAIT_ENTERED",
            {
                "wait_reasons": task.wait_reasons,
                "resume_conditions": task.resume_conditions,
                "failure_kind": task.last_failure_kind,
            },
        )

    def begin_handover(self, task: TaskState, reason: str) -> None:
        task.orchestrator_state = OrchestratorState.HANDOVER
        task.task_status = TaskStatus.RUNNING
        task.current_controller = Controller.NONE
        task.handover_status = "FREEZING"
        task.handover_reason = reason
        task.controller_epoch += 1
        self._persist_control_transition(task, "HANDOVER_STARTED", {"reason": reason})

    def complete_local_handover(self, task: TaskState, *, fresh_ui_observed: bool) -> None:
        if task.active_action_id:
            raise RuntimeError("In-flight action must be observed and settled before local control")
        if not fresh_ui_observed or not task.checkpoint_safe:
            raise RuntimeError("Fresh UI observation and safe checkpoint are required")
        if task.unresolved_side_effect_actions:
            raise RuntimeError("Unresolved side effects block local handover")
        task.orchestrator_state = OrchestratorState.LOCAL
        task.task_status = TaskStatus.RUNNING
        task.current_controller = Controller.LOCAL
        task.handover_status = "COMPLETED"
        self._persist_control_transition(task, "HANDOVER_COMPLETED", {"controller": "LOCAL"})

    def begin_sync(self, task: TaskState) -> None:
        task.orchestrator_state = OrchestratorState.SYNC
        task.current_controller = Controller.NONE
        task.handover_status = "FREEZING"
        task.sync_status = "SYNCING"
        task.controller_epoch += 1
        self._persist_control_transition(task, "SYNC_STARTED", {})

    @staticmethod
    async def await_cloud_plan(
        request: Awaitable[_PlanResult],
        *,
        probe: Callable[[], Awaitable[None]],
        interval: float,
    ) -> _PlanResult:
        """Observe the connection while planning; only the caller applies the plan."""
        async def monitor_pending_request() -> None:
            while True:
                await asyncio.sleep(interval)
                await probe()

        monitor = asyncio.create_task(monitor_pending_request())
        try:
            return await request
        finally:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor

    def synchronize(
        self,
        task: TaskState,
        client: CloudSyncClient,
    ) -> tuple[str, SyncAck]:
        return asyncio.run(self.synchronize_async(task, client))

    async def synchronize_async(
        self, task: TaskState, client: CloudSyncClient
    ) -> tuple[str, SyncAck]:
        if task.orchestrator_state != OrchestratorState.SYNC:
            raise RuntimeError("Task must be in SYNC")
        if task.active_action_id:
            raise RuntimeError("In-flight action must be settled before synchronization")
        target_version = task.state_version
        packager = ContextPackager(self.store)
        while True:
            batch_id, package = packager.build(task)
            ack = await client.synchronize_async(package)
            expected_ids = {event["event_id"] for event in package.events}
            if (
                ack.conflicts
                or ack.accepted_state_version != package.current_state_version
                or set(ack.accepted_event_ids) != expected_ids
            ):
                raise ValueError("Cloud ACK did not accept the complete incremental event range")
            updated = deepcopy(task)
            updated.cloud_ack_state_version = ack.accepted_state_version
            updated.last_synced_state_version = ack.accepted_state_version
            updated.pending_event_ids = [x for x in task.pending_event_ids if x not in expected_ids]
            accepted_actions = set(package.action_ledger_delta)
            updated.unsynced_action_ids = [x for x in task.unsynced_action_ids if x not in accepted_actions]
            updated.last_sync_at = utc_now()
            caught_up = ack.accepted_state_version >= target_version
            updated.sync_status = "ACKED" if caught_up else "SYNCING"
            self.store.acknowledge_sync_batch(batch_id, updated)
            vars(task).update(vars(updated))
            if caught_up:
                return batch_id, ack

    def complete_cloud_sync(self, task: TaskState, *, candidate_plan_validated: bool) -> None:
        if task.sync_status != "ACKED":
            raise RuntimeError("A valid sync ACK is required before cloud control")
        if task.unresolved_side_effect_actions:
            raise RuntimeError("Unresolved high-risk side effects block cloud control")
        if not candidate_plan_validated:
            raise RuntimeError("Cloud continuation plan must pass state, epoch and UI validation")
        task.orchestrator_state = OrchestratorState.CLOUD
        task.task_status = TaskStatus.RUNNING
        task.current_controller = Controller.CLOUD
        task.sync_status = "IN_SYNC"
        task.handover_status = "COMPLETED"
        self.store.transition(task, "SYNC_COMPLETED", {"controller": "CLOUD"})

    @staticmethod
    def validate_sync_plan(
        task: TaskState,
        plan: CloudPlan,
        active_request_id: str,
        *,
        first_step_preconditions_met: bool,
    ) -> tuple[bool, str]:
        """Validate against the cloud-accepted snapshot, not the later local ACK event."""
        return CloudPlanValidator.validate(
            plan,
            task,
            active_request_id,
            first_step_preconditions_met=first_step_preconditions_met,
            minimum_plan_version=task.plan_version,
            expected_state_version=task.last_synced_state_version,
        )

    def complete(self, task: TaskState, evidence: dict) -> None:
        task.orchestrator_state = OrchestratorState.COMPLETED
        task.task_status = TaskStatus.COMPLETED
        task.current_controller = Controller.NONE
        task.terminal_reason = "OBSERVER_CONFIRMED"
        self.store.transition(task, "TASK_COMPLETED", evidence)

    def abort(self, task: TaskState, reason: str) -> None:
        task.orchestrator_state = OrchestratorState.ABORTED
        task.task_status = TaskStatus.ABORTED
        task.current_controller = Controller.NONE
        task.terminal_reason = reason
        self.store.transition(task, "TASK_ABORTED", {"reason": reason})
