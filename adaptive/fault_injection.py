"""Deterministic, in-process fault injection for reproducible experiments."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import TaskState


@dataclass
class FaultSchedule:
    """Block cloud planning after a reproducible semantic trigger."""

    start_action: int | None = None
    duration_actions: int = 0
    after_fact: str | None = None
    after_step: str | None = None
    before_cloud_replan: bool = False
    triggered: bool = False
    trigger_action: int | None = None
    trigger_reason: str | None = None

    def __post_init__(self) -> None:
        if self.start_action is not None and self.start_action < 1:
            raise ValueError("fault start action must be at least 1")
        if self.duration_actions < 0:
            raise ValueError("fault duration must not be negative")

    @property
    def enabled(self) -> bool:
        has_trigger = (
            self.start_action is not None
            or self.after_fact is not None
            or self.after_step is not None
            or self.before_cloud_replan
        )
        return has_trigger and self.duration_actions > 0

    def _semantic_trigger(
        self,
        task: "TaskState | None",
        *,
        before_cloud_replan: bool,
    ) -> str | None:
        if self.before_cloud_replan and before_cloud_replan:
            return "BEFORE_CLOUD_REPLAN"
        if task is None:
            return None
        if self.after_fact:
            key, separator, expected = self.after_fact.partition("=")
            fact = task.goal_facts.get(key.strip())
            if separator and fact and fact.status == "ACHIEVED":
                observed = str(fact.observed_value).strip().upper()
                if observed == expected.strip().upper():
                    return f"AFTER_FACT:{self.after_fact}"
        if self.after_step:
            needle = self.after_step.strip().lower()
            id_match = any(
                needle == step_id.lower() for step_id in task.completed_steps
            )
            semantic_match = any(
                needle in step.lower() for step in task.completed_semantic_steps
            )
            if id_match or semantic_match:
                return f"AFTER_STEP:{self.after_step}"
        return None

    def active(
        self,
        action_number: int,
        task: "TaskState | None" = None,
        *,
        before_cloud_replan: bool = False,
    ) -> bool:
        if not self.enabled:
            return False
        if not self.triggered:
            reason: str | None = None
            if self.start_action is not None and action_number >= self.start_action:
                reason = f"AT_ACTION:{self.start_action}"
            reason = reason or self._semantic_trigger(
                task, before_cloud_replan=before_cloud_replan
            )
            if reason:
                self.triggered = True
                self.trigger_action = action_number
                self.trigger_reason = reason
        if not self.triggered or self.trigger_action is None:
            return False
        return self.trigger_action <= action_number < self.trigger_action + self.duration_actions

    def phase(self, action_number: int) -> str:
        if not self.enabled:
            return "ONLINE"
        if not self.triggered:
            return "PRE_FAULT"
        if self.active(action_number):
            return "FAULT_ACTIVE"
        return "RECOVERED"


@dataclass(frozen=True)
class UiPerturbationSchedule:
    """Inject one deterministic UI-state deviation during an experiment."""

    at_action: int | None = None
    kind: str = "home"
    invalidate_cached_plan: bool = False

    def __post_init__(self) -> None:
        if self.at_action is not None and self.at_action < 1:
            raise ValueError("UI perturbation action must be at least 1")
        if self.kind not in {"home", "back"}:
            raise ValueError(f"Unsupported UI perturbation: {self.kind}")

    def active(self, action_number: int) -> bool:
        return self.at_action is not None and action_number == self.at_action
