"""Cloud-plan validation and the Qwen3-4B one-step Mini-Planner client."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Optional
from uuid import uuid4

import requests

from config import ConfigLoader
from rpc_runtime.request_control import RequestControl

from .models import (
    CloudPlan,
    Controller,
    FailureKind,
    PlanStep,
    RiskLevel,
    StepStatus,
    TaskState,
    utc_now,
)
from .goal_facts import confirmed_facts


def _extract_json(text: str) -> dict[str, Any]:
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.I | re.S)
    candidate = fenced.group(1) if fenced else text[text.find("{"): text.rfind("}") + 1]
    if not candidate:
        raise ValueError("Planner response did not contain a JSON object")
    value = json.loads(candidate)
    if not isinstance(value, dict):
        raise ValueError("Planner response JSON must be an object")
    return value


@dataclass
class MiniPlannerResult:
    status: str
    instruction: Optional[str]
    preconditions: list[str]
    success_criteria: list[str]
    constraints: list[str]
    blocked_reason: Optional[str] = None


class MiniPlannerClient:
    """OpenAI-compatible text client; emits exactly one semantic step."""

    def __init__(
        self,
        api_url: str,
        model_name: str = "Qwen3-4B",
        timeout_seconds: float = 60.0,
        max_tokens: int = 512,
        temperature: float = 0.0,
        max_retries: int = 3,
        extra_body: Optional[dict[str, Any]] = None,
    ):
        self.api_url = api_url
        self.model_name = model_name
        self.timeout_seconds = timeout_seconds
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.max_retries = max(1, max_retries)
        self.extra_body = dict(extra_body or {})

    @staticmethod
    def _validated_result(data: dict[str, Any]) -> MiniPlannerResult:
        def string_list(field: str) -> list[str]:
            value = data.get(field)
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"Mini-Planner {field} must be an array of strings")
            return value

        result = MiniPlannerResult(
            status=str(data.get("status", "BLOCKED")).upper(),
            instruction=data.get("instruction"),
            preconditions=string_list("preconditions"),
            success_criteria=string_list("success_criteria"),
            constraints=string_list("constraints"),
            blocked_reason=data.get("blocked_reason"),
        )
        if result.status == "READY":
            if not result.instruction or not result.preconditions or not result.success_criteria or not result.constraints:
                raise ValueError("READY Mini-Planner result is missing required fields")
            instruction = str(result.instruction).strip()
            if re.fullmatch(r"[A-Z][A-Z0-9_]*", instruction):
                raise ValueError("instruction must be concrete natural language, not an action label")
            if not re.match(
                r"(?i)^(tap|click|swipe|type|enter|press|open|long[- ]press|wait)\b",
                instruction,
            ):
                raise ValueError(
                    "instruction must start with one directly executable interaction verb"
                )
        elif result.status == "BLOCKED":
            if result.instruction is not None or not result.blocked_reason:
                raise ValueError("BLOCKED Mini-Planner result must omit instruction and include blocked_reason")
        else:
            raise ValueError(f"Unsupported Mini-Planner status: {result.status}")
        return result

    @staticmethod
    def _target_app_is_open(ui_semantics: Optional[str], target_app: str) -> bool:
        ui = str(ui_semantics or "").strip().lower()
        escaped = re.escape(target_app)
        return bool(
            re.search(
                rf"\b{escaped}\b(?:\s+app)?\s+(?:is\s+)?(?:open|opened|displayed)\b",
                ui,
            )
            or re.search(
                rf"\b{escaped}\b\s+(?:screen|page|menu)\b",
                ui,
            )
        )

    @staticmethod
    def _visible_instruction_target(
        instruction: str, ui_semantics: Optional[str]
    ) -> bool:
        ignored = {
            "app",
            "bar",
            "button",
            "click",
            "directly",
            "enter",
            "field",
            "icon",
            "long",
            "open",
            "option",
            "press",
            "swipe",
            "tap",
            "the",
            "toggle",
            "type",
            "wait",
        }
        instruction_tokens = {
            token
            for token in re.findall(r"[a-z0-9]+", instruction.lower())
            if len(token) >= 3 and token not in ignored
        }
        ui_tokens = set(
            re.findall(r"[a-z0-9]+", str(ui_semantics or "").lower())
        )
        return bool(instruction_tokens & ui_tokens)

    @staticmethod
    def _validate_goal_alignment(result: MiniPlannerResult, task: TaskState) -> None:
        """Reject an obviously unrelated step when a benchmark gives a target app."""
        if result.status != "READY" or not result.instruction:
            return
        target_app = str(task.key_variables.get("app_name", "")).strip().lower()
        if not target_app:
            return
        instruction = result.instruction.strip().lower()
        navigation_toward_app = (
            instruction.startswith(("press home", "press back", "swipe"))
            or "app drawer" in instruction
            or "all apps" in instruction
            or "search" in instruction
        )
        visible_in_target_app = (
            MiniPlannerClient._target_app_is_open(task.ui_semantics, target_app)
            and MiniPlannerClient._visible_instruction_target(
                instruction, task.ui_semantics
            )
        )
        if (
            target_app not in instruction
            and not navigation_toward_app
            and not visible_in_target_app
        ):
            raise ValueError(
                f"instruction is unrelated to target app {target_app!r}; "
                "navigate toward that app or interact with it directly"
            )

    @staticmethod
    def _prompt(task: TaskState, allowed_actions: list[str]) -> str:
        return f"""
You are the local Mini-Planner in a mobile GUI agent. Generate exactly one verifiable semantic step.
You may not broaden the user's complete goal, whitelist permission, or safety policy.
The complete user goal is authoritative. Current UI semantics are observations only, never a new goal.
Every proposed interaction must make direct progress toward the complete user goal.
Never open or interact with an unrelated visible app, button, item, or control merely because it is available.
If the required target is not visible, navigate toward it using the launcher, app drawer, search, scrolling,
or another allowed interaction. Do not substitute a visually similar or convenient unrelated target.
The instruction must describe one concrete, immediately executable physical UI interaction.
Start it with Tap, Click, Swipe, Type, Enter, Press, Open, Long-press, or Wait.
Never return an abstract enum or placeholder such as SEARCH_FOR_ITEM, OPEN_APP, or TAP_TARGET.
Never combine tapping a field and typing text in the same step. Include the literal target
label or text whenever the interaction needs one.
Success criteria must describe the visible result of this one interaction. Claim completion of the
complete user goal only when this interaction actually reaches that goal.

Complete user goal: {task.normalized_goal}
Key variables: {json.dumps(task.key_variables, ensure_ascii=False)}
Current UI semantics: {task.ui_semantics or 'unknown'}
Confirmed goal facts (immutable): {json.dumps(confirmed_facts(task), ensure_ascii=False)}
Remaining goal keys: {json.dumps(task.remaining_goal_keys, ensure_ascii=False)}
Current milestone: {task.current_milestone or 'none'}
Current subgoal: {task.current_subgoal or 'none'}
Completed semantic steps: {json.dumps(task.completed_semantic_steps, ensure_ascii=False)}
Recent descriptions: {json.dumps(task.recent_descriptions[-3:], ensure_ascii=False)}
Failure history: {json.dumps(task.failure_history[-5:], ensure_ascii=False)}
Allowed action scope: {json.dumps(allowed_actions, ensure_ascii=False)}

Return JSON only:
{{
  "status": "READY or BLOCKED",
  "instruction": "one semantic step or null",
  "preconditions": ["..."],
  "success_criteria": ["..."],
  "constraints": ["..."],
  "blocked_reason": "required when BLOCKED, otherwise null"
}}
""".strip()

    def plan(self, task: TaskState, allowed_actions: list[str]) -> MiniPlannerResult:
        prompt = self._prompt(task, allowed_actions)
        payload = {
                "model": self.model_name,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": self.max_tokens,
                "temperature": self.temperature,
        }
        payload.update(self.extra_body)
        last_error: Optional[Exception] = None
        text = ""
        result: Optional[MiniPlannerResult] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                response = requests.post(
                    self.api_url,
                    json=payload,
                    timeout=self.timeout_seconds,
                )
                response.raise_for_status()
                body = response.json()
                text = str(body["choices"][0]["message"]["content"])
                print(f"\n========== RAW LOCAL MINI-PLANNER {attempt}/{self.max_retries} ==========\n{text}\n============================================")
                data = _extract_json(text)
                candidate = self._validated_result(data)
                self._validate_goal_alignment(candidate, task)
                result = candidate
                break
            except (requests.RequestException, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                last_error = exc
                print(f"Local Mini-Planner attempt {attempt} failed: {exc}")
                if text:
                    payload["messages"].extend(
                        [
                            {"role": "assistant", "content": text},
                            {
                                "role": "user",
                                "content": (
                                    f"Invalid response: {exc}. Return corrected JSON only. "
                                    "The instruction must be one concrete physical UI interaction "
                                    "with its literal target, never an abstract action label."
                                ),
                            },
                        ]
                    )
        if result is None:
            preview = text[:300].replace("\n", " ")
            raise RuntimeError(
                f"Local Mini-Planner did not return valid JSON after {self.max_retries} attempts; "
                f"last_error={last_error}; response={preview!r}"
            )
        return result

    @staticmethod
    def to_step(
        result: MiniPlannerResult,
        task: TaskState,
        subgoal_id: Optional[str] = None,
    ) -> PlanStep:
        if result.status != "READY" or not result.instruction:
            raise ValueError("Only READY results can become executable steps")
        return PlanStep(
            step_id=str(uuid4()),
            subgoal_id=subgoal_id or task.current_subgoal or str(uuid4()),
            step=result.instruction,
            expectation="; ".join(result.success_criteria),
            preconditions=result.preconditions,
            offline_allowed=True,
            risk_level=RiskLevel.LOW,
            status=StepStatus.PENDING,
            constraints=result.constraints,
            plan_source=Controller.LOCAL,
        )


class CloudPlanValidator:
    @staticmethod
    def _requests_toggle_state(text: str, key: str, state: str) -> bool:
        label = r"wi[- ]?fi" if key == "wifi" else r"bluetooth"
        if not re.search(label, text, re.I):
            return False
        verb = r"(?:turn|switch|set)\s+(?:the\s+)?(?:wi[- ]?fi|bluetooth)\s+" + state
        synonym = r"enable" if state == "on" else r"disable"
        return bool(re.search(verb, text, re.I) or re.search(rf"\b{synonym}\b", text, re.I))

    @staticmethod
    def _goal_conflict(plan: CloudPlan, task: TaskState) -> bool:
        """Reject repetitions or reversals of monotonic, confirmed goal facts."""
        for key, fact in task.goal_facts.items():
            if fact.status != "ACHIEVED":
                continue
            target = str(fact.target_value).lower()
            for item in plan.steps:
                step = item.step.lower()
                if key == "wifi":
                    if target in {"on", "off"} and (
                        CloudPlanValidator._requests_toggle_state(step, key, "on")
                        or CloudPlanValidator._requests_toggle_state(step, key, "off")
                    ):
                        return True
                elif key == "bluetooth":
                    if target in {"on", "off"} and (
                        CloudPlanValidator._requests_toggle_state(step, key, "on")
                        or CloudPlanValidator._requests_toggle_state(step, key, "off")
                    ):
                        return True
                elif key in {"date", "title", "description", "start_time", "end_time"}:
                    if target and target in step and re.search(
                        r"\b(?:enter|type|set|select|choose|change)\b", step
                    ):
                        return True
        return False

    @staticmethod
    def validate(
        plan: CloudPlan,
        task: TaskState,
        active_request_id: str,
        *,
        first_step_preconditions_met: bool,
        minimum_plan_version: Optional[int] = None,
        expected_state_version: Optional[int] = None,
    ) -> tuple[bool, str]:
        if plan.plan_scope != "FULL_REMAINING_TASK":
            return False, "PLAN_SCHEMA_INVALID"
        if plan.task_id != task.task_id:
            return False, "PLAN_SCHEMA_INVALID"
        if plan.request_id != active_request_id:
            return False, "PLAN_SCHEMA_INVALID"
        if plan.controller_epoch != task.controller_epoch:
            return False, "PLAN_SCHEMA_INVALID"
        expected_version = task.state_version if expected_state_version is None else expected_state_version
        if plan.based_on_state_version != expected_version:
            return False, "PLAN_SCHEMA_INVALID"
        if minimum_plan_version is not None and plan.plan_version <= minimum_plan_version:
            return False, "PLAN_SCHEMA_INVALID"
        if not plan.steps:
            return False, "PLAN_SCHEMA_INVALID"
        if not first_step_preconditions_met:
            return False, "FIRST_STEP_NOT_APPLICABLE"
        if CloudPlanValidator._goal_conflict(plan, task):
            return False, "PLAN_GOAL_CONFLICT"
        return True, "VALID"


class PlanningRequestManager:
    """Tracks active request ids so timed-out/cancelled responses stay invalid."""

    def __init__(self):
        self._active: dict[str, tuple[str, int, int]] = {}
        self._invalid: set[str] = set()

    def create(self, task: TaskState) -> str:
        request_id = str(uuid4())
        self._active[request_id] = (task.task_id, task.state_version, task.controller_epoch)
        return request_id

    def invalidate(self, request_id: str) -> None:
        self._active.pop(request_id, None)
        self._invalid.add(request_id)

    def is_valid(self, request_id: str, task: TaskState) -> bool:
        return (
            request_id not in self._invalid
            and self._active.get(request_id) == (task.task_id, task.state_version, task.controller_epoch)
        )

    def complete(self, request_id: str) -> None:
        self._active.pop(request_id, None)


class PlanningFailure(RuntimeError):
    """A cloud planning failure with a controller-safe classification."""

    def __init__(self, kind: FailureKind, message: str):
        super().__init__(message)
        self.kind = kind


class CloudPlannerClient:
    """Versioned cloud planning with a total wait budget across all retries."""

    def __init__(
        self,
        api_url: str,
        model_name: str,
        api_key: Optional[str],
        *,
        total_wait_budget_seconds: float = 60.0,
        max_retries: int = 3,
        temperature: float = 0.0,
        max_tokens: int = 2000,
        extra_body: Optional[dict[str, Any]] = None,
        session: Any = requests,
        sleep_fn: Any = time.sleep,
        monotonic_fn: Any = time.monotonic,
    ):
        self.api_url = api_url
        self.model_name = model_name
        self.api_key = api_key
        self.total_wait_budget_seconds = total_wait_budget_seconds
        self.max_retries = max_retries
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.extra_body = dict(extra_body or {})
        self.session = session
        self.sleep_fn = sleep_fn
        self.monotonic_fn = monotonic_fn
        self.requests = PlanningRequestManager()

    @classmethod
    def from_config_loader(cls, config: ConfigLoader) -> "CloudPlannerClient":
        llm = config.get_llm_config()
        return cls(
            llm["api_url"],
            llm["model_name"],
            config.get_llm_api_key(),
            total_wait_budget_seconds=float(llm.get(
                "cloud_wait_budget_seconds",
                config.get_adaptive_config().get("cloud_wait_budget_seconds", 60),
            )),
            max_retries=int(llm.get("max_retry", 3)),
            temperature=float(llm.get("temperature", 0)),
            max_tokens=int(llm.get("max_tokens", 2000)),
            extra_body=llm.get("extra_body"),
        )

    def request_plan(self, task: TaskState, context: dict[str, Any]) -> tuple[str, CloudPlan]:
        request_id = self.requests.create(task)
        try:
            return request_id, self.generate_plan(task, context, request_id)
        except Exception:
            self.requests.invalidate(request_id)
            raise

    def generate_plan(
        self,
        task: TaskState,
        context: dict[str, Any],
        request_id: str,
        *,
        control: RequestControl | None = None,
    ) -> CloudPlan:
        prompt = self._prompt(task, request_id, context)
        started = self.monotonic_fn()

        def remaining_budget() -> float:
            remaining = self.total_wait_budget_seconds - (self.monotonic_fn() - started)
            return min(remaining, control.remaining()) if control is not None else remaining

        delay = 1.0
        last_error: Optional[Exception] = None
        last_kind = FailureKind.CLOUD_SERVICE_ERROR
        for attempt in range(self.max_retries):
            if control is not None:
                control.check()
            remaining = remaining_budget()
            if remaining <= 0:
                break
            try:
                headers = {"Content-Type": "application/json"}
                if self.api_key:
                    headers["Authorization"] = f"Bearer {self.api_key}"
                payload = {
                    "model": self.model_name,
                    "temperature": self.temperature,
                    "max_tokens": self.max_tokens,
                    "messages": [{"role": "user", "content": prompt}],
                }
                payload.update(self.extra_body)
                response = self.session.post(
                    self.api_url,
                    headers=headers,
                    json=payload,
                    timeout=remaining,
                )
                response.raise_for_status()
                body = response.json()
                choice = body["choices"][0]
                content = choice["message"]["content"]
                if choice.get("finish_reason") == "length":
                    raise ValueError(
                        f"Planner JSON was truncated at max_tokens={self.max_tokens}"
                    )
                try:
                    raw_plan = _extract_json(content)
                except (ValueError, json.JSONDecodeError) as exc:
                    last_kind = FailureKind.PLAN_RESPONSE_INVALID
                    raise exc
                try:
                    plan = cloud_plan_from_dict(raw_plan)
                except (KeyError, TypeError, ValueError) as exc:
                    last_kind = FailureKind.PLAN_SCHEMA_INVALID
                    raise exc
                return plan
            except Exception as exc:
                last_error = exc
                if isinstance(exc, requests.ConnectionError):
                    last_kind = FailureKind.NETWORK_CONNECTION_ERROR
                elif isinstance(exc, requests.Timeout):
                    last_kind = FailureKind.NETWORK_TIMEOUT
                elif isinstance(exc, requests.HTTPError):
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    last_kind = (
                        FailureKind.RATE_LIMITED
                        if status == 429
                        else FailureKind.CLOUD_SERVICE_ERROR
                    )
                elif isinstance(exc, (KeyError, TypeError)):
                    last_kind = FailureKind.PLAN_RESPONSE_INVALID
                # A deterministic model will otherwise repeat the same invalid
                # schema on every retry. Give it the validator's concrete
                # rejection while keeping the original contract intact.
                prompt = (
                    f"{prompt}\n\nThe previous response was rejected by the plan "
                    f"validator: {exc}. Return a corrected JSON object. In "
                    'particular, plan_source must be the exact string "CLOUD".'
                )
                remaining = remaining_budget()
                if attempt + 1 >= self.max_retries or remaining <= delay:
                    break
                if control is None:
                    self.sleep_fn(delay)
                else:
                    control.sleep(delay)
                delay *= 2
        if control is not None:
            control.check()
        raise PlanningFailure(
            last_kind,
            f"Cloud planning did not return a valid plan within the total wait budget: {last_error}",
        )

    @staticmethod
    def _prompt(task: TaskState, request_id: str, context: dict[str, Any]) -> str:
        return f"""
Generate a versioned semantic plan for a mobile GUI agent. Do not execute GUI actions.
Plan from the CURRENT UI all the way to completion of the complete user goal.
Return the full ordered sequence of all remaining semantic GUI steps in one response.
This is not rolling one-step planning: do not stop after the next action and do not
wait for another cloud planning call to supply later predictable steps. A one-step
plan is valid only when that single semantic GUI step completes the entire user goal.
Return JSON only with exactly these plan fields:
plan_id, plan_version, task_id, request_id, based_on_state_version,
controller_epoch, plan_scope, plan_source, steps, created_at.
Each step must contain exactly these typed fields:
- step_id: non-empty string unique within this plan
- step: non-empty executable GUI instruction string
- expectation: non-empty visible completion-evidence string
- preconditions: JSON array of zero or more strings (never a single string)
- offline_allowed: JSON boolean
- risk_level: exact string LOW, MEDIUM, or HIGH
- status: exact string PENDING

PLAN LENGTH POLICY:
- First determine N, the number of remaining semantic GUI steps actually needed
  to complete this particular goal from the current UI.
- There is no default, preferred, minimum target, or fixed example length for N;
  N must be at least 1 and must be chosen solely from the task and current UI.
- Return exactly N step objects. Do not merge necessary steps to imitate a short
  plan, and do not split or invent steps to imitate a longer plan.
- Include every currently predictable step through final goal completion. Use one
  step only if one step truly completes the entire goal.
- Every step must request an executable GUI action or input. Do not create
  observation-only steps such as "locate", "inspect", "verify", or "confirm".
  Put visibility requirements in preconditions and merge "locate then tap" into
  one actionable tap step. The executor must never act merely to verify state.
- Each step must operate on exactly one currently visible control or perform one
  text input. Do not combine alternatives or sequential controls with "or" (for
  example, "tap + or Add Event"). When one control opens a predictable chooser,
  menu, dialog, or picker, make selecting the next control a separate step with
  its own visible expectation.
- A text-input step must provide the complete intended field value and its
  expectation must state that exact value. The runtime replaces existing text;
  never create a separate backspace/delete/clear-text step before typing.
- Treat the current UI semantics and completed semantic steps as authoritative
  execution state. Do not repeat a setting change already confirmed complete.
- Plan only for remaining_goal_keys. Confirmed facts are monotonic: never delete,
  repeat, or reverse an ACHIEVED fact. In particular, never turn a confirmed OFF
  target back on or a confirmed ON target back off.
- During repair, the first step must be directly executable on the current UI.
  Later steps may depend on surfaces produced by earlier steps and must not be
  rejected merely because their controls are not visible yet. Never assume a
  field exists on the current UI; if a Duration field is absent, do not operate
  it until a preceding step reaches a surface where it is visible.
- When failure history says the official evaluator rejected an observed
  completion, treat the exact saved/submitted goal state as incorrect. Plan
  corrective actions from the current UI (for example, open Edit and replace
  the incorrect value); do not merely navigate Back, Close, or dismiss the UI.
- Start the first remaining step on the exact surface described by current UI
  semantics. When a modal dialog, pop-up, sheet, or panel is open, do not try to
  reach obscured background controls with a navigation swipe or background tap.
  First use a visible Done, Close, Back, or equivalent dismissal action, unless
  the required target control is directly visible and actionable inside it.
- Never assume that an option from a sibling Settings category is visible on the
  current category page. Explicitly navigate back to the Settings main page before
  opening a different top-level category such as Connected devices.
- For directional gestures, preserve the literal direction required by the step.

STRICT ENUM CONTRACT:
- plan_source identifies the active controller, not the planner name, model name,
  schema version, or algorithm.
- The top-level plan_source value MUST be the exact uppercase string "CLOUD".
- Never return values such as "semantic_planner_v1", a model name, or "LOCAL".
- Every step status MUST be the exact uppercase string "PENDING".
- Every risk_level MUST be exactly one of "LOW", "MEDIUM", or "HIGH".

FIELD CONTRACT (this is a type contract, not an example plan):
- plan_id: unique string
- plan_version: integer
- task_id: exact string "{task.task_id}"
- request_id: exact string "{request_id}"
- based_on_state_version: exact integer {task.state_version}
- controller_epoch: exact integer {task.controller_epoch}
- plan_scope: exact string "FULL_REMAINING_TASK"
- plan_source: exact string "CLOUD"
- steps: non-empty JSON array containing exactly the independently chosen N
  step objects; every step_id must be unique
- created_at: ISO-8601 timestamp string

task_id: {task.task_id}
request_id: {request_id}
state_version: {task.state_version}
controller_epoch: {task.controller_epoch}
complete user goal: {task.user_goal}
normalized goal: {task.normalized_goal}
key variables: {json.dumps(task.key_variables, ensure_ascii=False)}
confirmed facts: {json.dumps(confirmed_facts(task), ensure_ascii=False)}
remaining goal keys: {json.dumps(task.remaining_goal_keys, ensure_ascii=False)}
task constraints: {json.dumps(task.task_constraints, ensure_ascii=False)}
current application/page: {task.current_app} / {task.current_page}
current UI semantics: {task.ui_semantics}
current plan id/version: {task.plan_id} / {task.plan_version}
completed steps: {json.dumps(task.completed_steps, ensure_ascii=False)}
completed semantic steps: {json.dumps(task.completed_semantic_steps, ensure_ascii=False)}
completed milestones: {json.dumps(task.completed_milestones, ensure_ascii=False)}
failure history: {json.dumps(task.failure_history[-5:], ensure_ascii=False)}
unresolved side effects: {json.dumps(task.unresolved_side_effect_actions, ensure_ascii=False)}
additional packaged context: {json.dumps(context, ensure_ascii=False)}
The returned plan_version must be greater than the current plan version when a current plan exists.
The final step's expectation must describe completion of the complete user goal.
Do not wrap the JSON in Markdown and do not add fields outside this contract.
""".strip()


def cloud_plan_from_dict(data: dict[str, Any]) -> CloudPlan:
    required = {
        "plan_id", "plan_version", "task_id", "request_id", "based_on_state_version",
        "controller_epoch", "plan_scope", "plan_source", "steps", "created_at",
    }
    missing = required - set(data)
    if missing:
        raise ValueError(f"Cloud plan missing required fields: {sorted(missing)}")
    # Model-generated enum values occasionally differ only in casing or
    # surrounding whitespace. Normalize that harmless variation, while still
    # rejecting a genuinely different controller such as LOCAL.
    plan_source = str(data["plan_source"]).strip().upper()
    if plan_source != "CLOUD":
        raise ValueError(
            f"Cloud plan_source must be CLOUD, got {data['plan_source']!r}"
        )
    plan_scope = str(data["plan_scope"]).strip().upper()
    if plan_scope != "FULL_REMAINING_TASK":
        raise ValueError(
            "Cloud plan_scope must be FULL_REMAINING_TASK, "
            f"got {data['plan_scope']!r}"
        )
    data = dict(data)
    data["plan_source"] = plan_source
    data["plan_scope"] = plan_scope
    if not isinstance(data["steps"], list) or not data["steps"]:
        raise ValueError("Cloud plan steps must be a non-empty list")
    step_required = {
        "step_id", "step", "expectation", "preconditions", "offline_allowed", "risk_level", "status"
    }
    for index, step in enumerate(data["steps"]):
        if not isinstance(step, dict):
            raise ValueError(f"Cloud plan step {index} must be an object")
        step_missing = step_required - set(step)
        if step_missing:
            raise ValueError(f"Cloud plan step {index} missing fields: {sorted(step_missing)}")
        if not isinstance(step["preconditions"], list) or not all(
            isinstance(item, str) for item in step["preconditions"]
        ):
            raise ValueError(
                f"Cloud plan step {index} preconditions must be an array of strings"
            )
        if not isinstance(step["offline_allowed"], bool):
            raise ValueError(f"Cloud plan step {index} offline_allowed must be a boolean")
        instruction = str(step["step"]).strip()
        if re.match(
            r"(?i)^(verify|inspect|check|confirm|locate|observe|no\s+(?:further\s+)?gui\s+action)\b",
            instruction,
        ):
            raise ValueError(
                f"Cloud plan step {index} is observation-only; "
                "verification belongs in expectation, not an executable step"
            )
    return CloudPlan(
        plan_id=data["plan_id"],
        plan_version=int(data["plan_version"]),
        task_id=data["task_id"],
        request_id=data["request_id"],
        based_on_state_version=int(data["based_on_state_version"]),
        controller_epoch=int(data["controller_epoch"]),
        plan_scope=data["plan_scope"],
        plan_source=Controller(data.get("plan_source", "CLOUD")),
        steps=[PlanStep.from_dict(x) for x in data["steps"]],
        # The model is not an authoritative clock. Persist the client receive
        # time so experiment timestamps remain comparable across planners.
        created_at=utc_now(),
    )
