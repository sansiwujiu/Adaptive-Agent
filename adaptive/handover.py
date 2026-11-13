"""Explicit handover/synchronization phase coordinator."""

from __future__ import annotations

from typing import Callable, Optional

from .models import NetworkState, NetworkStatus, TaskState
from .orchestrator import AdaptiveOrchestrator, AdmissionResult
from .storage import SQLiteStateStore


class HandoverAndSyncManager:
    """Performs migration mechanics; state-transition authority remains the orchestrator."""

    def __init__(self, orchestrator: AdaptiveOrchestrator, store: SQLiteStateStore):
        self.orchestrator = orchestrator
        self.store = store

    def cloud_to_local(
        self,
        task: TaskState,
        network: NetworkState,
        *,
        task_type: str,
        ui_observable: bool,
        needs_new_plan: bool,
        cached_step_available: bool,
        cloud_planning_unavailable: bool,
        observe_fresh_ui: Callable[[], bool],
        settle_inflight: Optional[Callable[[], bool]] = None,
    ) -> AdmissionResult:
        self.orchestrator.begin_handover(task, "network_or_cloud_unavailable")
        if task.active_action_id:
            settled = bool(settle_inflight and settle_inflight())
            if not settled or task.active_action_id:
                self.orchestrator.enter_safe_wait(
                    task,
                    ["IN_FLIGHT_ACTION_NOT_SETTLED"],
                    ["ACTION_RESULT_SETTLED"],
                )
                return AdmissionResult(False, ["IN_FLIGHT_ACTION_NOT_SETTLED"])
        safe = not task.unresolved_side_effect_actions and ui_observable
        self.store.create_checkpoint(task, safe=safe)
        admission = self.orchestrator.local_admission(
            task,
            network,
            task_type=task_type,
            ui_observable=ui_observable,
            needs_new_plan=needs_new_plan,
            cached_step_available=cached_step_available,
            cloud_planning_unavailable=cloud_planning_unavailable,
        )
        if not admission.allowed:
            self.orchestrator.enter_safe_wait(
                task,
                admission.reasons,
                ["LOCAL_ADMISSION_CONDITIONS_SATISFIED"],
            )
            return admission
        fresh = observe_fresh_ui()
        if not fresh:
            self.orchestrator.enter_safe_wait(task, ["UI_NOT_OBSERVABLE"], ["FRESH_UI_OBSERVATION"])
            return AdmissionResult(False, ["UI_NOT_OBSERVABLE"], admission.whitelist)
        # The fresh observation is a recoverability-relevant state change; checkpoint it again.
        self.store.create_checkpoint(task, safe=not task.unresolved_side_effect_actions)
        self.orchestrator.complete_local_handover(task, fresh_ui_observed=True)
        return admission

    def local_to_sync(self, task: TaskState, network: NetworkState) -> None:
        if network.status != NetworkStatus.STABLE or not network.observation_valid:
            raise RuntimeError("Only a valid STABLE connectivity observation can start SYNC")
        self.orchestrator.begin_sync(task)
