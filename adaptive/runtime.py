"""Compose the Adaptive-Agent runtime."""

from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
from pathlib import Path
from typing import Any, Optional

from .models import CloudPlan, Controller, NetworkState, OrchestratorState, StepStatus, TaskState, TaskStatus
from .goal_facts import initialize_goal_facts
from .orchestrator import AdaptiveOrchestrator
from .planners import CloudPlanValidator, MiniPlannerClient
from .storage import SQLiteStateStore
from .whitelist import TaskWhitelist


DEFAULT_DATABASE_PATH = "data/adaptive_agent_state.sqlite3"
_LEGACY_DATABASE_PATH = "data/ecoagent_state.sqlite3"


@dataclass
class RuntimeConfig:
    database_path: str
    whitelist_path: str
    local_retry_limit: int = 2
    no_progress_limit: int = 2


class AdaptiveRuntime:
    """Composes state, policy and planners without assuming a cloud transport."""

    def __init__(self, config: RuntimeConfig, mini_planner: MiniPlannerClient):
        self.store = SQLiteStateStore(config.database_path)
        self.whitelist = TaskWhitelist(config.whitelist_path)
        self.orchestrator = AdaptiveOrchestrator(
            self.store,
            self.whitelist,
            max_local_retries=config.local_retry_limit,
            max_no_progress=config.no_progress_limit,
        )
        self.mini_planner = mini_planner

    @classmethod
    def from_config_loader(cls, config_loader: Any) -> "AdaptiveRuntime":
        adaptive = config_loader.get_adaptive_config()
        mini = config_loader.get_mini_planner_config()
        database_path = adaptive.get("database_path", DEFAULT_DATABASE_PATH)
        if (
            Path(database_path) == Path(DEFAULT_DATABASE_PATH)
            and not Path(database_path).exists()
            and Path(_LEGACY_DATABASE_PATH).is_file()
        ):
            database_path = _LEGACY_DATABASE_PATH
        return cls(
            RuntimeConfig(
                database_path=database_path,
                whitelist_path=adaptive.get("whitelist_path", "config/task_whitelist.yaml"),
                local_retry_limit=int(adaptive.get("local_retry_limit", 2)),
                no_progress_limit=int(adaptive.get("no_progress_limit", 2)),
            ),
            MiniPlannerClient(
                api_url=mini.get("api_url", "http://127.0.0.1:8802/v1/chat/completions"),
                model_name=mini.get("model_name", "Qwen3-4B"),
                timeout_seconds=float(mini.get("timeout_seconds", 60)),
                max_tokens=int(mini.get("max_tokens", 512)),
                temperature=float(mini.get("temperature", 0.0)),
                max_retries=int(mini.get("max_retries", 3)),
                extra_body=mini.get("extra_body"),
            ),
        )

    def initialize_task(
        self,
        goal: str,
        *,
        task_type: str,
        key_variables: dict[str, Any],
        ui_semantics: str,
        screenshot_ref: str,
        cloud_available: bool,
    ) -> TaskState:
        task = TaskState.new(
            goal,
            key_variables=dict(key_variables, task_type=task_type),
            ui_semantics=ui_semantics,
            screenshot_ref=screenshot_ref,
            orchestrator_state=OrchestratorState.CLOUD if cloud_available else OrchestratorState.SAFE_WAIT,
            current_controller=Controller.CLOUD if cloud_available else Controller.NONE,
        )
        task.recent_descriptions = [ui_semantics]
        task.goal_facts = initialize_goal_facts(task_type, goal, key_variables)
        task.remaining_goal_keys = list(task.goal_facts)
        self.store.create_task(task)
        # Planning/execution is not scheduled until this durable checkpoint exists.
        self.store.create_checkpoint(task, safe=True)
        return task

    def activate_offline_start(
        self,
        task: TaskState,
        network: NetworkState,
        *,
        task_type: str,
        ui_observable: bool,
        cloud_planning_unavailable: bool,
    ) -> tuple[bool, list[str]]:
        admission = self.orchestrator.local_admission(
            task,
            network,
            task_type=task_type,
            ui_observable=ui_observable,
            needs_new_plan=True,
            cached_step_available=False,
            cloud_planning_unavailable=cloud_planning_unavailable,
        )
        if not admission.allowed:
            self.orchestrator.enter_safe_wait(
                task, admission.reasons, ["LOCAL_ADMISSION_CONDITIONS_SATISFIED"]
            )
            return False, admission.reasons
        task.orchestrator_state = OrchestratorState.LOCAL
        task.current_controller = Controller.LOCAL
        task.task_status = TaskStatus.RUNNING
        task.wait_reasons = []
        task.resume_conditions = []
        self.store.transition(task, "OFFLINE_LOCAL_STARTED", {})
        return True, []

    def accept_cloud_plan(
        self,
        task: TaskState,
        plan: CloudPlan,
        active_request_id: str,
        *,
        first_step_preconditions_met: bool,
        require_newer_version: bool = False,
    ) -> tuple[bool, str]:
        valid, reason = CloudPlanValidator.validate(
            plan,
            task,
            active_request_id,
            first_step_preconditions_met=first_step_preconditions_met,
            minimum_plan_version=task.plan_version if require_newer_version else None,
        )
        if not valid:
            task.invalidation_reason = reason
            task.last_failure_kind = (
                "PLAN_SCHEMA_INVALID"
                if reason == "PLAN_SCHEMA_INVALID"
                else "PLAN_PRECONDITION_INVALID"
            )
            self.store.transition(
                task,
                "CLOUD_PLAN_REJECTED",
                {
                    "plan_id": plan.plan_id,
                    "reason": reason,
                    "failure_kind": task.last_failure_kind,
                },
            )
            return False, reason
        task.plan_id = plan.plan_id
        task.plan_version = plan.plan_version
        task.plan_source = Controller.CLOUD
        task.plan_status = "VALID"
        task.based_on_state_version = plan.based_on_state_version
        task.steps = plan.steps
        task.cached_cloud_plan_id = plan.plan_id
        task.cached_cloud_plan_version = plan.plan_version
        task.cached_cloud_steps = deepcopy(plan.steps)
        task.pending_steps = [step.step_id for step in plan.steps]
        task.current_step = plan.steps[0]
        task.current_step_id = plan.steps[0].step_id
        task.current_step_attempt_count = 0
        task.current_step_attempts = []
        task.no_progress_count = 0
        task.current_step.status = StepStatus.ACTIVE
        self.store.transition(
            task,
            "CLOUD_PLAN_ACCEPTED",
            {
                "plan_id": plan.plan_id,
                "plan_scope": plan.plan_scope,
                "cached_step_count": len(plan.steps),
            },
        )
        return True, "VALID"

    def create_local_step(self, task: TaskState, allowed_actions: list[str]) -> Optional[str]:
        if task.orchestrator_state != OrchestratorState.LOCAL or task.current_controller != Controller.LOCAL:
            raise RuntimeError("Mini-Planner may run only after LOCAL control is committed")
        result = self.mini_planner.plan(task, allowed_actions)
        if result.status == "BLOCKED":
            task.blocked_reason = result.blocked_reason
            self.store.transition(task, "LOCAL_PLANNER_BLOCKED", {"reason": result.blocked_reason})
            return None
        step = self.mini_planner.to_step(result, task, subgoal_id=task.current_subgoal)
        task.plan_version += 1
        task.plan_id = task.plan_id or f"local-{task.task_id}"
        task.plan_source = Controller.LOCAL
        task.plan_status = "VALID"
        task.steps = [step]
        task.pending_steps = [step.step_id]
        task.current_step = step
        task.current_step_id = step.step_id
        task.current_step_attempt_count = 0
        task.current_step_attempts = []
        task.no_progress_count = 0
        task.current_subgoal = step.subgoal_id
        step.status = StepStatus.ACTIVE
        self.store.transition(task, "LOCAL_STEP_ACCEPTED", {"step_id": step.step_id})
        return step.step_id

    def advance_step(self, task: TaskState) -> bool:
        """Activate the next planned semantic step after Observer-confirmed completion."""
        if not task.current_step_id:
            return False
        try:
            index = next(i for i, step in enumerate(task.steps) if step.step_id == task.current_step_id)
        except StopIteration:
            return False
        task.pending_steps = [x for x in task.pending_steps if x != task.current_step_id]
        next_index = index + 1
        if next_index >= len(task.steps):
            task.current_step = None
            task.current_step_id = None
            task.current_step_attempt_count = 0
            task.current_step_attempts = []
            task.no_progress_count = 0
            self.store.transition(task, "PLAN_EXHAUSTED", {})
            return False
        next_step = task.steps[next_index]
        next_step.status = StepStatus.ACTIVE
        task.current_step = next_step
        task.current_step_id = next_step.step_id
        task.current_step_attempt_count = 0
        task.current_step_attempts = []
        task.no_progress_count = 0
        self.store.transition(task, "STEP_ACTIVATED", {"step_id": next_step.step_id})
        return True
