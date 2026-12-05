"""Shared data contracts for the adaptive device-cloud runtime."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import uuid4


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StrEnum(str, Enum):
    def __str__(self) -> str:
        return self.value


class TaskStatus(StrEnum):
    RUNNING = "RUNNING"
    WAITING = "WAITING"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"


class OrchestratorState(StrEnum):
    CLOUD = "CLOUD"
    HANDOVER = "HANDOVER"
    LOCAL = "LOCAL"
    SYNC = "SYNC"
    SAFE_WAIT = "SAFE_WAIT"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"


class Controller(StrEnum):
    CLOUD = "CLOUD"
    LOCAL = "LOCAL"
    NONE = "NONE"


class NetworkStatus(StrEnum):
    STABLE = "STABLE"
    DEGRADED = "DEGRADED"
    OFFLINE = "OFFLINE"
    RECOVERING = "RECOVERING"


class RiskLevel(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class StepStatus(StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    INVALID = "INVALID"
    BLOCKED = "BLOCKED"


class ActionStatus(StrEnum):
    INTENDED = "INTENDED"
    ISSUED = "ISSUED"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    COMPENSATED = "COMPENSATED"
    CANCELLED = "CANCELLED"


class SafetyDecisionType(StrEnum):
    ALLOW = "ALLOW"
    REQUIRE_CONFIRMATION = "REQUIRE_CONFIRMATION"
    BLOCK = "BLOCK"
    SAFE_WAIT = "SAFE_WAIT"


class ActionResult(StrEnum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    UNCERTAIN = "UNCERTAIN"
    EXECUTION_ERROR = "EXECUTION_ERROR"


class StepProgress(StrEnum):
    IN_PROGRESS = "IN_PROGRESS"
    STEP_COMPLETED = "STEP_COMPLETED"
    STEP_BLOCKED = "STEP_BLOCKED"
    STEP_UNKNOWN = "STEP_UNKNOWN"


class TaskProgress(StrEnum):
    TASK_IN_PROGRESS = "TASK_IN_PROGRESS"
    TASK_COMPLETED = "TASK_COMPLETED"
    TASK_UNKNOWN = "TASK_UNKNOWN"


class FailureKind(StrEnum):
    NETWORK_CONNECTION_ERROR = "NETWORK_CONNECTION_ERROR"
    NETWORK_TIMEOUT = "NETWORK_TIMEOUT"
    CLOUD_SERVICE_ERROR = "CLOUD_SERVICE_ERROR"
    CLOUD_OVERLOADED = "CLOUD_OVERLOADED"
    CLOUD_REQUEST_REJECTED = "CLOUD_REQUEST_REJECTED"
    PLAN_STALE = "PLAN_STALE"
    RATE_LIMITED = "RATE_LIMITED"
    PLAN_RESPONSE_INVALID = "PLAN_RESPONSE_INVALID"
    PLAN_SCHEMA_INVALID = "PLAN_SCHEMA_INVALID"
    PLAN_PRECONDITION_INVALID = "PLAN_PRECONDITION_INVALID"
    OBSERVER_UNAVAILABLE = "OBSERVER_UNAVAILABLE"
    EXECUTOR_ERROR = "EXECUTOR_ERROR"


@dataclass
class GoalFact:
    key: str
    target_value: Any
    observed_value: Any = None
    status: str = "UNKNOWN"
    evidence: list[str] = field(default_factory=list)
    confidence: float = 0.0
    observed_at: Optional[str] = None
    state_version: int = 0

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "GoalFact":
        return cls(**dict(value))


@dataclass
class StepAttempt:
    action_type: str
    parameters: dict[str, Any]
    before_ui_summary: str
    after_ui_summary: str
    step_progress: str
    ui_changed: bool
    evidence: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "StepAttempt":
        return cls(**dict(value))


@dataclass
class PlanStep:
    step_id: str
    step: str
    expectation: str
    preconditions: list[str]
    offline_allowed: bool
    risk_level: RiskLevel
    status: StepStatus = StepStatus.PENDING
    subgoal_id: Optional[str] = None
    constraints: list[str] = field(default_factory=list)
    plan_source: Controller = Controller.CLOUD

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "PlanStep":
        data = dict(value)
        data["risk_level"] = RiskLevel(data.get("risk_level", "LOW"))
        data["status"] = StepStatus(data.get("status", "PENDING"))
        data["plan_source"] = Controller(data.get("plan_source", "CLOUD"))
        data.setdefault("preconditions", [])
        return cls(**data)


@dataclass
class CloudPlan:
    plan_id: str
    plan_version: int
    task_id: str
    request_id: str
    based_on_state_version: int
    controller_epoch: int
    steps: list[PlanStep]
    plan_scope: str = "FULL_REMAINING_TASK"
    plan_source: Controller = Controller.CLOUD
    created_at: str = field(default_factory=utc_now)


@dataclass
class TaskState:
    task_id: str
    session_id: str
    user_goal: str
    normalized_goal: str
    task_constraints: list[str] = field(default_factory=list)
    key_variables: dict[str, Any] = field(default_factory=dict)
    goal_facts: dict[str, GoalFact] = field(default_factory=dict)
    remaining_goal_keys: list[str] = field(default_factory=list)
    privacy_tags: list[str] = field(default_factory=list)
    task_status: TaskStatus = TaskStatus.RUNNING
    orchestrator_state: OrchestratorState = OrchestratorState.CLOUD
    current_controller: Controller = Controller.CLOUD
    controller_epoch: int = 0
    handover_status: str = "IDLE"
    handover_reason: Optional[str] = None
    sync_status: str = "IN_SYNC"
    terminal_reason: Optional[str] = None
    state_version: int = 0
    plan_id: Optional[str] = None
    plan_version: int = 0
    plan_source: Optional[Controller] = None
    plan_status: Optional[str] = None
    based_on_state_version: Optional[int] = None
    current_step_id: Optional[str] = None
    current_step: Optional[PlanStep] = None
    steps: list[PlanStep] = field(default_factory=list)
    # Durable, immutable snapshot of the latest complete cloud plan. Local
    # one-step planning uses ``steps`` but must not destroy this cache.
    cached_cloud_plan_id: Optional[str] = None
    cached_cloud_plan_version: int = 0
    cached_cloud_steps: list[PlanStep] = field(default_factory=list)
    completed_steps: list[str] = field(default_factory=list)
    pending_steps: list[str] = field(default_factory=list)
    invalidation_reason: Optional[str] = None
    completed_milestones: list[str] = field(default_factory=list)
    current_milestone: Optional[str] = None
    pending_milestones: list[str] = field(default_factory=list)
    completed_semantic_steps: list[str] = field(default_factory=list)
    current_subgoal: Optional[str] = None
    current_app: Optional[str] = None
    current_activity: Optional[str] = None
    current_page: Optional[str] = None
    ui_semantics: Optional[str] = None
    recent_descriptions: list[str] = field(default_factory=list)
    ui_fingerprint: Optional[str] = None
    screenshot_ref: Optional[str] = None
    observed_at: Optional[str] = None
    observation_confidence: Optional[float] = None
    active_action_id: Optional[str] = None
    last_action_id: Optional[str] = None
    last_action_result: Optional[str] = None
    local_retry_count: int = 0
    consecutive_failure_count: int = 0
    no_progress_count: int = 0
    # Number of consecutive atomic actions attempted for the active semantic
    # step without Observer-confirmed completion. This is separate from
    # ``no_progress_count`` because a UI can change while the agent is still
    # oscillating or following an obsolete step.
    current_step_attempt_count: int = 0
    current_step_attempts: list[StepAttempt] = field(default_factory=list)
    failure_history: list[dict[str, Any]] = field(default_factory=list)
    last_failure_kind: Optional[str] = None
    last_observation: Optional[dict[str, Any]] = None
    task_risk_level: RiskLevel = RiskLevel.LOW
    pending_user_confirmation: Optional[str] = None
    unresolved_side_effect_actions: list[str] = field(default_factory=list)
    blocked_reason: Optional[str] = None
    offline_permission: bool = False
    wait_reasons: list[str] = field(default_factory=list)
    resume_conditions: list[str] = field(default_factory=list)
    latest_checkpoint_id: Optional[str] = None
    checkpoint_state_version: Optional[int] = None
    checkpoint_created_at: Optional[str] = None
    checkpoint_safe: bool = False
    checkpoint_ref: Optional[str] = None
    last_synced_state_version: int = 0
    cloud_ack_state_version: int = 0
    pending_event_ids: list[str] = field(default_factory=list)
    unsynced_action_ids: list[str] = field(default_factory=list)
    conflict_reason: Optional[str] = None
    last_sync_at: Optional[str] = None
    updated_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def new(
        cls,
        user_goal: str,
        normalized_goal: Optional[str] = None,
        key_variables: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> "TaskState":
        return cls(
            task_id=str(uuid4()),
            session_id=str(uuid4()),
            user_goal=user_goal,
            normalized_goal=normalized_goal or user_goal.strip(),
            key_variables=key_variables or {},
            **kwargs,
        )

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "TaskState":
        data = dict(value)
        data["task_status"] = TaskStatus(data.get("task_status", "RUNNING"))
        data["orchestrator_state"] = OrchestratorState(data.get("orchestrator_state", "CLOUD"))
        data["current_controller"] = Controller(data.get("current_controller", "CLOUD"))
        data["task_risk_level"] = RiskLevel(data.get("task_risk_level", "LOW"))
        if data.get("plan_source"):
            data["plan_source"] = Controller(data["plan_source"])
        data["steps"] = [PlanStep.from_dict(x) for x in data.get("steps", [])]
        data["cached_cloud_steps"] = [
            PlanStep.from_dict(x) for x in data.get("cached_cloud_steps", [])
        ]
        data["goal_facts"] = {
            key: GoalFact.from_dict(fact)
            for key, fact in data.get("goal_facts", {}).items()
        }
        data["current_step_attempts"] = [
            StepAttempt.from_dict(x) for x in data.get("current_step_attempts", [])
        ]
        if data.get("current_step"):
            data["current_step"] = PlanStep.from_dict(data["current_step"])
        return cls(**data)


@dataclass
class NetworkState:
    status: NetworkStatus
    api_reachable: Optional[bool] = None
    probe_latency_ms: Optional[float] = None
    request_latency_ms: Optional[float] = None
    timeout_rate: Optional[float] = None
    failure_rate: Optional[float] = None
    consecutive_errors: int = 0
    consecutive_successes: int = 0
    bandwidth: Optional[float] = None
    last_success_time: Optional[str] = None
    last_plan_success_time: Optional[str] = None
    last_error_type: Optional[str] = None
    sample_count: int = 0
    updated_at: str = field(default_factory=utc_now)
    valid_until: Optional[str] = None
    observation_valid: bool = False


@dataclass
class ActionCandidate:
    action_id: str
    action_type: str
    parameters: dict[str, Any]
    target_ref: str
    preconditions: list[str]
    based_on_state_version: int
    controller_epoch: int
    plan_id: Optional[str]
    plan_version: int
    risk_level: RiskLevel = RiskLevel.LOW
    ledger_required: bool = False
    reversible: bool = False
    explicitly_authorized: bool = False
    cloud_reviewed: bool = False
    semantic_key: Optional[str] = None
    parameter_hash: Optional[str] = None


@dataclass
class ActionRecord:
    action_id: str
    task_id: str
    step_id: Optional[str]
    plan_id: Optional[str]
    plan_version: int
    controller_epoch: int
    based_on_state_version: int
    risk_level: RiskLevel
    ledger_required: bool
    action_type: str
    target_ref: str
    parameter_summary: str
    parameter_hash: str
    semantic_key: str
    status: ActionStatus = ActionStatus.INTENDED
    milestone_id: Optional[str] = None
    state_version: int = 0
    local_parameter_ref: Optional[str] = None
    preconditions: list[str] = field(default_factory=list)
    expected_effect: Optional[str] = None
    retry_of: Optional[str] = None
    idempotency_key: Optional[str] = None
    execution_evidence: Optional[dict[str, Any]] = None
    verification_evidence: Optional[dict[str, Any]] = None
    compensation_action_id: Optional[str] = None
    planned_at: str = field(default_factory=utc_now)
    issued_at: Optional[str] = None
    confirmed_at: Optional[str] = None
    updated_at: str = field(default_factory=utc_now)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ActionRecord":
        data = dict(value)
        data["risk_level"] = RiskLevel(data["risk_level"])
        data["status"] = ActionStatus(data["status"])
        return cls(**data)


@dataclass
class ObservationResult:
    observation_id: str
    action_id: str
    before_ui_summary: str
    after_ui_summary: str
    action_result: ActionResult
    ui_changed: bool
    step_progress: StepProgress
    task_progress: TaskProgress
    evidence: list[str]
    confidence: float
    uncertainty_reason: Optional[str] = None


@dataclass
class SafetyDecision:
    decision_id: str
    action_id: str
    decision: SafetyDecisionType
    reason_code: str
    required_conditions: list[str]
    confirmation_token: Optional[str]
    based_on_state_version: int
    controller_epoch: int
    expires_at: Optional[str]
    created_at: str = field(default_factory=utc_now)
