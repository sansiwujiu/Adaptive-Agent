"""Single-action execution lifecycle, structured observation, and escalation."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Optional
from uuid import uuid4

from .models import (
    ActionCandidate,
    ActionRecord,
    ActionResult,
    ActionStatus,
    NetworkStatus,
    ObservationResult,
    SafetyDecision,
    SafetyDecisionType,
    StepProgress,
    StepStatus,
    TaskProgress,
    TaskState,
    StepAttempt,
    utc_now,
)


def repeated_action_block_reason(
    task: TaskState, candidate: ActionCandidate
) -> Optional[str]:
    """Block a third identical atomic action after two incomplete attempts."""
    recent = task.current_step_attempts[-2:]
    if len(recent) < 2:
        return None
    same = all(
        attempt.action_type.upper() == candidate.action_type.upper()
        and attempt.parameters == candidate.parameters
        and attempt.step_progress == StepProgress.IN_PROGRESS.value
        for attempt in recent
    )
    if not same:
        return None
    return "REPEATED_IDENTICAL_ACTION_WITHOUT_PROGRESS"
from .safety import SafetyManager
from .storage import SQLiteStateStore


@dataclass
class ExecutionRecord:
    raw_model_output: str
    action_type: str
    parameters: dict[str, Any]
    adb_command: Optional[str]
    return_code: int
    started_at: str
    finished_at: str
    duration_ms: float
    possible_side_effect: bool
    error: Optional[str] = None
    before_screenshot_ref: Optional[str] = None
    after_screenshot_ref: Optional[str] = None


class ActionCoordinator:
    """Executes at most one atomic GUI action and settles it before another."""

    def __init__(self, store: SQLiteStateStore, safety: SafetyManager):
        self.store = store
        self.safety = safety

    @staticmethod
    def finalize_candidate(candidate: ActionCandidate, persistent_side_effect: bool) -> ActionCandidate:
        classified_risk, ledger_required = SafetyManager.classify(candidate.action_type, persistent_side_effect)
        rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
        if rank[classified_risk.value] > rank[candidate.risk_level.value]:
            candidate.risk_level = classified_risk
        candidate.ledger_required = ledger_required or candidate.risk_level.value == "HIGH"
        normalized = json.dumps(candidate.parameters, sort_keys=True, ensure_ascii=False)
        candidate.parameter_hash = hashlib.sha256(normalized.encode()).hexdigest()
        if not candidate.semantic_key:
            material = f"{candidate.action_type}|{candidate.target_ref}|{candidate.parameter_hash}"
            candidate.semantic_key = hashlib.sha256(material.encode()).hexdigest()
        return candidate

    def prepare(
        self,
        task: TaskState,
        candidate: ActionCandidate,
        network_status: NetworkStatus,
        *,
        persistent_side_effect: bool,
        ui_preconditions_met: bool,
        confirmation_token: Optional[str] = None,
        privacy_allowed: bool = True,
    ) -> SafetyDecision:
        if task.active_action_id:
            raise RuntimeError("Only one GUI action may be in flight")
        self.finalize_candidate(candidate, persistent_side_effect)
        if candidate.ledger_required:
            try:
                self.store.get_action_record(candidate.action_id)
            except KeyError:
                record = ActionRecord(
                    action_id=candidate.action_id,
                    task_id=task.task_id,
                    step_id=task.current_step_id,
                    plan_id=task.plan_id,
                    plan_version=task.plan_version,
                    controller_epoch=task.controller_epoch,
                    based_on_state_version=candidate.based_on_state_version,
                    risk_level=candidate.risk_level,
                    ledger_required=True,
                    action_type=candidate.action_type,
                    target_ref=candidate.target_ref,
                    parameter_summary=f"fields={sorted(candidate.parameters)}",
                    parameter_hash=candidate.parameter_hash or "",
                    semantic_key=candidate.semantic_key or "",
                    preconditions=list(candidate.preconditions),
                )
                self.store.create_action_record(task, record)
                # INTENDED persistence is an internal state event; safety evaluates the latest state.
                candidate.based_on_state_version = task.state_version
        return self.safety.assess(
            task,
            candidate,
            network_status,
            ui_preconditions_met=ui_preconditions_met,
            confirmation_token=confirmation_token,
            privacy_allowed=privacy_allowed,
        )

    def reject_confirmation(self, task: TaskState, candidate: ActionCandidate) -> None:
        if candidate.ledger_required:
            self.store.transition_action(
                task, candidate.action_id, ActionStatus.CANCELLED, {"cancel_reason": "user_rejected"}
            )
        if task.current_step:
            task.current_step.status = StepStatus.BLOCKED
        task.pending_user_confirmation = None
        self.store.transition(task, "USER_CONFIRMATION_REJECTED", {"action_id": candidate.action_id})

    def execute_and_observe(
        self,
        task: TaskState,
        candidate: ActionCandidate,
        safety_decision: SafetyDecision,
        execute_fn: Callable[[ActionCandidate], ExecutionRecord],
        observe_fn: Callable[[ExecutionRecord], ObservationResult],
    ) -> tuple[ExecutionRecord, ObservationResult]:
        if safety_decision.decision != SafetyDecisionType.ALLOW:
            raise PermissionError(f"Safety decision is {safety_decision.decision}")
        if task.active_action_id:
            raise RuntimeError("Only one GUI action may be in flight")
        if candidate.ledger_required:
            self.store.transition_action(
                task, candidate.action_id, ActionStatus.ISSUED, {"decision_id": safety_decision.decision_id}
            )
        task.active_action_id = candidate.action_id
        self.store.transition(task, "ACTION_STARTED", {"action_id": candidate.action_id})
        started = time.monotonic()
        try:
            execution = execute_fn(candidate)
        except Exception as exc:
            finished = utc_now()
            execution = ExecutionRecord(
                raw_model_output="",
                action_type=candidate.action_type,
                parameters=candidate.parameters,
                adb_command=None,
                return_code=-1,
                started_at=utc_now(),
                finished_at=finished,
                duration_ms=(time.monotonic() - started) * 1000,
                possible_side_effect=candidate.ledger_required,
                error=str(exc),
            )
        try:
            observation = observe_fn(execution)
        except Exception as exc:
            observation = ObservationResult(
                observation_id=str(uuid4()),
                action_id=candidate.action_id,
                before_ui_summary=task.ui_semantics or "unknown",
                after_ui_summary=task.ui_semantics or "unknown",
                action_result=ActionResult.EXECUTION_ERROR,
                ui_changed=False,
                step_progress=StepProgress.STEP_UNKNOWN,
                task_progress=TaskProgress.TASK_UNKNOWN,
                evidence=[],
                confidence=0.0,
                uncertainty_reason=f"Observer error: {exc}",
            )
        if execution.error or execution.return_code != 0:
            detail = execution.error or f"ADB command exited with code {execution.return_code}"
            observation.action_result = ActionResult.EXECUTION_ERROR
            observation.step_progress = StepProgress.STEP_UNKNOWN
            observation.task_progress = TaskProgress.TASK_UNKNOWN
            observation.confidence = 0.0
            observation.evidence = list(observation.evidence) + [detail]
            observation.uncertainty_reason = f"Execution error: {detail}"
        self.store.append_action_trace(
            task.task_id,
            task.current_step_id,
            {
                "action_type": execution.action_type,
                "action_parameters": execution.parameters,
                "adb_command": execution.adb_command,
                "execution_result": execution.return_code,
                "before_screenshot_ref": execution.before_screenshot_ref,
                "after_screenshot_ref": execution.after_screenshot_ref,
                "started_at": execution.started_at,
                "finished_at": execution.finished_at,
                "duration_ms": execution.duration_ms,
                "execution_error": execution.error,
            },
        )
        if candidate.ledger_required:
            ledger_status = {
                ActionResult.SUCCESS: ActionStatus.CONFIRMED,
                ActionResult.FAILED: ActionStatus.FAILED,
                ActionResult.UNCERTAIN: ActionStatus.UNKNOWN,
                ActionResult.EXECUTION_ERROR: ActionStatus.UNKNOWN,
            }[observation.action_result]
            self.store.transition_action(task, candidate.action_id, ledger_status, asdict(observation))
            if ledger_status == ActionStatus.UNKNOWN and candidate.action_id not in task.unresolved_side_effect_actions:
                task.unresolved_side_effect_actions.append(candidate.action_id)
            elif ledger_status in {ActionStatus.CONFIRMED, ActionStatus.FAILED}:
                task.unresolved_side_effect_actions = [x for x in task.unresolved_side_effect_actions if x != candidate.action_id]

        task.active_action_id = None
        task.last_action_id = candidate.action_id
        task.last_action_result = observation.action_result.value
        task.last_observation = asdict(observation)
        task.ui_semantics = observation.after_ui_summary
        task.recent_descriptions = (task.recent_descriptions + [observation.after_ui_summary])[-3:]
        task.observed_at = utc_now()
        task.observation_confidence = observation.confidence
        if observation.action_result in {ActionResult.FAILED, ActionResult.EXECUTION_ERROR}:
            task.consecutive_failure_count += 1
            task.local_retry_count += 1
        elif observation.action_result == ActionResult.SUCCESS:
            task.consecutive_failure_count = 0
        if observation.step_progress == StepProgress.IN_PROGRESS:
            task.current_step_attempt_count += 1
            if not observation.ui_changed:
                task.no_progress_count += 1
            else:
                task.no_progress_count = 0
        elif observation.step_progress in {StepProgress.STEP_COMPLETED, StepProgress.STEP_BLOCKED}:
            task.current_step_attempt_count = 0
            task.no_progress_count = 0
        if task.current_step:
            if observation.step_progress == StepProgress.STEP_COMPLETED:
                task.current_step.status = StepStatus.COMPLETED
                task.local_retry_count = 0
                if task.current_step.step_id not in task.completed_steps:
                    task.completed_steps.append(task.current_step.step_id)
                if task.current_step.step not in task.completed_semantic_steps:
                    task.completed_semantic_steps.append(task.current_step.step)
            elif observation.step_progress == StepProgress.STEP_BLOCKED:
                task.current_step.status = StepStatus.BLOCKED
        task.current_step_attempts.append(
            StepAttempt(
                action_type=execution.action_type,
                parameters=dict(execution.parameters),
                before_ui_summary=observation.before_ui_summary,
                after_ui_summary=observation.after_ui_summary,
                step_progress=observation.step_progress.value,
                ui_changed=observation.ui_changed,
                evidence=list(observation.evidence),
            )
        )
        task.current_step_attempts = task.current_step_attempts[-3:]
        self.store.transition(task, "ACTION_OBSERVED", {"observation": asdict(observation)})
        return execution, observation


class EscalationDetector:
    """Advises the orchestrator; it never mutates orchestration state."""

    def __init__(self, retry_limit: int = 2, no_progress_limit: int = 2):
        self.retry_limit = retry_limit
        self.no_progress_limit = no_progress_limit

    def decide(
        self,
        task: TaskState,
        network_status: NetworkStatus,
        *,
        whitelist_allowed: bool,
        ui_recognized: bool,
        step_still_applicable: bool,
        cross_app_or_long_reasoning: bool = False,
        high_risk_out_of_scope: bool = False,
    ) -> dict[str, Any]:
        cloud_available = network_status in {NetworkStatus.STABLE, NetworkStatus.DEGRADED}
        if task.last_observation and task.last_observation.get("task_progress") == TaskProgress.TASK_COMPLETED.value:
            decision, trigger = "COMPLETE", "OBSERVER_TASK_COMPLETED"
        elif task.unresolved_side_effect_actions:
            decision, trigger = "SAFE_WAIT", "UNKNOWN_SIDE_EFFECT"
        elif not ui_recognized:
            decision, trigger = ("REQUEST_CLOUD", "UI_UNRECOGNIZED") if cloud_available else ("SAFE_WAIT", "UI_UNRECOGNIZED")
        elif cross_app_or_long_reasoning:
            decision, trigger = ("REQUEST_CLOUD", "COMPLEX_REASONING") if cloud_available else ("SAFE_WAIT", "COMPLEX_REASONING")
        elif high_risk_out_of_scope:
            decision, trigger = "SAFE_WAIT", "RISK_OUT_OF_LOCAL_SCOPE"
        elif (
            task.current_step_attempt_count >= self.retry_limit
            or task.no_progress_count >= self.no_progress_limit
            or task.local_retry_count >= self.retry_limit
        ):
            decision, trigger = ("REQUEST_CLOUD", "LOCAL_BUDGET_EXHAUSTED") if cloud_available else ("SAFE_WAIT", "LOCAL_BUDGET_EXHAUSTED")
        elif not step_still_applicable and whitelist_allowed:
            decision, trigger = "LOCAL_REPLAN", "STEP_INVALID"
        elif not whitelist_allowed:
            decision, trigger = ("REQUEST_CLOUD", "NOT_WHITELISTED") if cloud_available else ("SAFE_WAIT", "NOT_WHITELISTED")
        else:
            decision, trigger = "CONTINUE_LOCAL", "STEP_APPLICABLE"
        return {
            "decision": decision,
            "trigger": trigger,
            "related_subgoal_id": task.current_subgoal,
            "failure_count": task.consecutive_failure_count,
            "retry_count": task.local_retry_count,
            "no_progress_count": task.no_progress_count,
            "required_context": [],
            "safe_to_continue": decision in {"CONTINUE_LOCAL", "LOCAL_REPLAN"},
        }
