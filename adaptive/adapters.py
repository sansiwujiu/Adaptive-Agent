"""Adapters for Adaptive-Agent's executor and observer services."""

from __future__ import annotations

import subprocess
import time
import re
import json
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import uuid4

from agent.naming import normalize_executor_name
from utils import mai_ui_utils, ui_tars_utils

from .execution import ExecutionRecord
from .models import (
    ActionCandidate,
    ActionResult,
    ObservationResult,
    PlanStep,
    RiskLevel,
    StepProgress,
    StepStatus,
    TaskProgress,
    TaskState,
)


def _evidence_list(value: Any) -> list[str]:
    """Normalize occasional single-string observer evidence without splitting it."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return [str(value)]


def _completion_contradicted(evidence: list[str]) -> bool:
    """Reject STEP_COMPLETED when evidence explicitly says the target was not met."""
    if not evidence:
        return False
    negative_phrases = (
        "not visible",
        "is not displayed",
        "is not open",
        "did not open",
        "has not opened",
        "not present",
        "not selected",
        "does not display",
        "does not contain",
        "no evidence of",
        "no text has been entered",
        "field is empty",
        "field is focused and empty",
        "field is active and empty",
        "not the ",
    )
    negative_items = [
        item
        for item in evidence
        if any(phrase in item.lower() for phrase in negative_phrases)
    ]
    # Mixed evidence is common for compound tasks: one item can positively
    # confirm the action target while another notes that an unrelated control
    # is not visible (for example Bluetooth is active while the Wi-Fi tile is
    # hidden). Only reject completion when every evidence item is negative.
    return bool(negative_items) and len(negative_items) == len(evidence)


def _expectation_contradicted(
    expectation: str,
    after_ui_summary: str,
    evidence: list[str],
) -> bool:
    """Catch destination/state mismatches that a learned observer overlooked."""
    expected = expectation.lower()
    after_summary = after_ui_summary.lower()
    observed = " ".join([after_ui_summary, *evidence]).lower()

    # Opening a system overlay must be confirmed by visible overlay content.
    # A gesture, a changed home screen, or a thin status/navigation indicator
    # is not sufficient evidence that the notification shade / Quick Settings
    # actually opened.
    expects_system_overlay = (
        "notification shade" in expected or "quick settings" in expected
    )
    overlay_content_visible = any(
        phrase in observed
        for phrase in (
            "quick settings",
            "notification panel",
            "notification card",
            "settings tile",
            "tiles are visible",
            "tile is visible",
            "brightness slider",
        )
    )
    if expects_system_overlay and not overlay_content_visible:
        return True

    # Compare explicit calendar dates rather than requiring free-form screen
    # names to match verbatim. For example, "event creation screen" and
    # "New Event creation screen" describe the same destination, while
    # October 27 and October 23 are a real, deterministic contradiction.
    months = {
        name: number
        for number, name in enumerate(
            (
                "january", "february", "march", "april", "may", "june",
                "july", "august", "september", "october", "november", "december",
            ),
            start=1,
        )
    }

    def explicit_dates(text: str) -> set[tuple[int, int]]:
        dates = {
            (int(month), int(day))
            for _year, month, day in re.findall(
                r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", text
            )
        }
        for month_name, day in re.findall(
            r"\b(" + "|".join(months) + r")\s+(\d{1,2})\b", text
        ):
            dates.add((months[month_name], int(day)))
        return dates

    expected_dates = explicit_dates(expected)
    observed_dates = explicit_dates(after_summary)
    if expected_dates and observed_dates and expected_dates.isdisjoint(observed_dates):
        return True

    # Exact field values and clock times are deterministic completion evidence.
    # Opening/focusing their editor is only progress; the requested value must
    # be visible before the semantic step can complete.
    field_value = re.search(
        r"(?i)\bfield\b.*?\b(?:displays|contains|populated\s+with)\s+['\"](.+?)['\"]",
        expectation,
    )
    if field_value and field_value.group(1).lower() not in after_summary:
        return True

    time_pattern = r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b"
    expected_times = set(re.findall(time_pattern, expected))
    observed_times = set(re.findall(time_pattern, after_summary))
    if expected_times and observed_times and expected_times.isdisjoint(observed_times):
        return True

    destination = re.search(
        r"(?:the\s+)?(.+?\b(?:page|screen|view|dialog)\b.*?)\s+"
        r"(?:is\s+displayed|is\s+open|opens)\b",
        expected,
    )
    if destination:
        target = destination.group(1).strip(" ' \"")
        compound_target = " opens " in target or " and its " in target
        ignored = {"the", "a", "an", "is", "its", "for", "current", "main"}
        # Date identity is checked above after normalizing ISO and month-name
        # forms. Do not require a free-form UI summary to repeat the year or
        # month text verbatim (for example, "October 27 (Fri)" legitimately
        # omits "2023").
        if expected_dates:
            ignored.update(months)
        target_terms = {
            token
            for token in re.findall(r"[a-z0-9]+", target)
            if token not in ignored and not (expected_dates and token.isdigit())
        }
        summary_terms = set(re.findall(r"[a-z0-9]+", after_summary))
        if not compound_target and target_terms and not target_terms.issubset(summary_terms):
            return True

    expects_on = any(
        phrase in expected
        for phrase in (" on position", "shows on", "is enabled", "enabled/on")
    )
    expects_off = any(
        phrase in expected
        for phrase in (" off position", "shows off", "is disabled", "disabled/off")
    )
    observed_on = any(
        phrase in observed
        for phrase in (" on position", "shows on", "is enabled", "enabled/on")
    )
    observed_off = any(
        phrase in observed
        for phrase in (" off position", "shows off", "is disabled", "disabled/off")
    )
    return (expects_on and observed_off and not observed_on) or (
        expects_off and observed_on and not observed_off
    )


def _action_cannot_complete_step(step: str, action_type: Optional[str]) -> bool:
    """Reject completion when the executed atomic action cannot satisfy the step."""
    if not action_type:
        return False
    text_entry_step = bool(
        re.search(r"(?i)\b(?:enter|type|input|fill)\b", step)
        and re.search(r"(?i)\b(?:field|text|title|description|name|message)\b", step)
    )
    return text_entry_step and action_type.upper() != "TYPE"


_SEMANTIC_STOPWORDS = {
    "a", "an", "the", "is", "are", "be", "currently", "visible", "displayed",
    "open", "opened", "showing", "shows", "with", "on", "screen",
}


def _preconditions_supported_by_semantics(
    preconditions: list[str], ui_semantics: Optional[str]
) -> bool:
    """Resolve a self-contradictory false result using the latest UI summary."""
    if not ui_semantics:
        return False
    visible_terms = set(re.findall(r"[a-z0-9]+", ui_semantics.lower()))
    for condition in preconditions:
        required = {
            token
            for token in re.findall(r"[a-z0-9]+", condition.lower())
            if token not in _SEMANTIC_STOPWORDS
        }
        if not required or not required.issubset(visible_terms):
            return False
    return True
_HIGH_STEP_TERMS = {
    "send": "SEND_MESSAGE",
    "delete": "DELETE",
    "pay": "PAY",
    "transfer": "TRANSFER",
    "submit": "SUBMIT",
    "publish": "PUBLISH",
}
_MEDIUM_STEP_TERMS = {
    "save draft": "SAVE_DRAFT",
    "download": "DOWNLOAD",
}
_SETTING_MUTATION_TERMS = (
    "modify setting",
    "change setting",
    "enable setting",
    "disable setting",
    "toggle setting",
    "turn on",
    "turn off",
)


def _semantic_action_type(step: PlanStep, raw_type: str) -> str:
    text = step.step.lower()
    for term, action_type in _HIGH_STEP_TERMS.items():
        if term in text:
            return action_type
    for term, action_type in _MEDIUM_STEP_TERMS.items():
        if term in text:
            return action_type
    if any(term in text for term in _SETTING_MUTATION_TERMS):
        return "MODIFY_SETTING"
    return raw_type.upper()


class DeviceExecutorAdapter:
    """Produces and executes one atomic action even if a model emits several."""

    def __init__(self, eco_agent: Any):
        self.eco_agent = eco_agent
        self.executor_name = normalize_executor_name(eco_agent.name)
        self._raw_outputs: dict[str, str] = {}

    def propose(self, step: PlanStep, image_data_url: str, task: TaskState) -> ActionCandidate:
        instruction = step.step
        if task.current_step_attempts:
            recent = [
                {
                    "action_type": attempt.action_type,
                    "parameters": attempt.parameters,
                    "after_ui_summary": attempt.after_ui_summary,
                    "step_progress": attempt.step_progress,
                    "evidence": attempt.evidence,
                }
                for attempt in task.current_step_attempts[-3:]
            ]
            instruction = (
                f"{step.step}\nRecent attempts for this same step: "
                f"{json.dumps(recent, ensure_ascii=False)}\n"
                "Choose one atomic action that makes new progress toward the expectation. "
                "Do not repeat an identical ineffective action."
            )
        output = self.eco_agent._infer_next_action(image_data_url, instruction)
        if self.executor_name == "mai-ui":
            parameters = mai_ui_utils.extract_tool_call(output)
            raw_type = str(parameters.get("action", "UNKNOWN"))
            # ``adb shell input text`` appends to the focused field. A TYPE
            # action represents the complete value requested by the semantic
            # step, so replace stale content instead of accumulating it.
            if raw_type.lower() == "type":
                parameters["replace_existing"] = True
            # App launch is a supported semantic action. When the accepted plan
            # explicitly asks to open Android Settings, prefer its deterministic
            # intent over a visually grounded launcher click.
            if re.search(
                r"(?i)\b(?:open|launch|tap|click)\b.*\bsettings\s+app\b",
                step.step,
            ):
                parameters = {"action": "open", "text": "Settings"}
                raw_type = "open"
            # The semantic plan is authoritative about an explicit swipe
            # direction. Small executors occasionally invert it even though the
            # requested direction is unambiguous (for example, "swipe down"
            # becoming direction=up). Keep visual grounding for the coordinate,
            # but deterministically preserve the planned direction.
            if raw_type.lower() == "swipe":
                direction = re.search(
                    r"(?i)\bswipe\s+(up|down|left|right)\b", step.step
                )
                if direction:
                    parameters["direction"] = direction.group(1).lower()
        elif self.executor_name == "ui-tars":
            actions = ui_tars_utils._split_actions(ui_tars_utils.extract_action_block(output))
            if not actions:
                raise ValueError("Executor returned no action")
            parameters = {"action_text": actions[0]}
            raw_type = actions[0].split("(", 1)[0]
        else:
            raise NotImplementedError(
                "Adaptive single-action execution currently supports mai-ui and ui-tars"
            )
        action_id = str(uuid4())
        self._raw_outputs[action_id] = output
        return ActionCandidate(
            action_id=action_id,
            action_type=_semantic_action_type(step, raw_type),
            parameters=parameters,
            target_ref=step.step,
            preconditions=list(step.preconditions),
            based_on_state_version=task.state_version,
            controller_epoch=task.controller_epoch,
            plan_id=task.plan_id,
            plan_version=task.plan_version,
            risk_level=step.risk_level,
            cloud_reviewed=step.plan_source.value == "CLOUD" and step.risk_level == RiskLevel.HIGH,
        )

    def execute(self, candidate: ActionCandidate) -> ExecutionRecord:
        started_at = datetime.now(timezone.utc).isoformat()
        started = time.monotonic()
        error: Optional[str] = None
        return_code = -1
        command: Optional[str] = None
        try:
            if self.executor_name == "mai-ui":
                argv = mai_ui_utils.parse_action_to_adb_argv(candidate.parameters)
                command = mai_ui_utils.parse_action_to_adb(candidate.parameters)
            else:
                argv = None
                command = ui_tars_utils.parse_action_to_adb(candidate.parameters["action_text"])
            if not command:
                raise ValueError("Unsupported or invalid atomic action")
            if command.startswith("WAIT:"):
                time.sleep(float(command.split(":", 1)[1]))
                return_code = 0
            elif command.startswith("TERMINATE:") or command == "ANSWER":
                return_code = 0
            elif argv:
                # Avoid interpreting user text through the Windows command
                # shell. The argv value retains only Android remote-shell
                # escaping and safely supports apostrophes and punctuation.
                if candidate.parameters.get("replace_existing"):
                    select_all = subprocess.run(
                        [
                            "adb", "shell", "input", "keycombination",
                            "KEYCODE_CTRL_LEFT", "KEYCODE_A",
                        ],
                        shell=False,
                        check=False,
                    )
                    if select_all.returncode != 0:
                        raise RuntimeError(
                            "Could not select the existing text before replacement"
                        )
                    delete_selected = subprocess.run(
                        ["adb", "shell", "input", "keyevent", "KEYCODE_DEL"],
                        shell=False,
                        check=False,
                    )
                    if delete_selected.returncode != 0:
                        raise RuntimeError(
                            "Could not clear the selected text before replacement"
                        )
                    command = (
                        "adb shell input keycombination KEYCODE_CTRL_LEFT KEYCODE_A; "
                        "adb shell input keyevent KEYCODE_DEL; " + command
                    )
                proc = subprocess.run(argv, shell=False, check=False)
                return_code = proc.returncode
            else:
                proc = subprocess.run(command, shell=True, check=False)
                return_code = proc.returncode
        except Exception as exc:
            error = str(exc)
        finished_at = datetime.now(timezone.utc).isoformat()
        return ExecutionRecord(
            raw_model_output=self._raw_outputs.pop(candidate.action_id, ""),
            action_type=candidate.action_type,
            parameters=candidate.parameters,
            adb_command=command,
            return_code=return_code,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=(time.monotonic() - started) * 1000,
            possible_side_effect=candidate.ledger_required,
            error=error,
        )


class DeviceObserverAdapter:
    """Add adaptive schemas to the shared observer transport."""

    def __init__(self, eco_agent: Any):
        self.eco_agent = eco_agent

    def validate_preconditions(
        self,
        image_data_url: str,
        preconditions: list[str],
        ui_semantics: Optional[str],
    ) -> tuple[bool, float, list[str]]:
        if not preconditions:
            return True, 1.0, []
        data = self.eco_agent._validate_observer_preconditions(
            image_data_url,
            preconditions,
            ui_semantics,
        )
        met = bool(data.get("met"))
        confidence = float(data.get("confidence", 0.0))
        evidence = _evidence_list(data.get("evidence"))
        if (
            not met
            and confidence >= 0.9
            and not _completion_contradicted(evidence)
            and _preconditions_supported_by_semantics(preconditions, ui_semantics)
        ):
            met = True
            evidence = [*evidence, "Accepted from current UI semantics"]
        return met, confidence, evidence

    def observe(
        self,
        action_id: str,
        before_image: str,
        after_image: str,
        step: PlanStep,
        task: TaskState,
        action_type: Optional[str] = None,
    ) -> ObservationResult:
        remaining_steps = [
            candidate.step
            for candidate in task.steps
            if candidate.step_id != step.step_id
            and candidate.status in {StepStatus.PENDING, StepStatus.ACTIVE}
        ]
        data = self.eco_agent._infer_transition_observation(
            before_image,
            after_image,
            step.step,
            step.expectation,
            task_goal=task.user_goal,
            remaining_steps=remaining_steps,
        )
        evidence = _evidence_list(data.get("evidence"))
        step_progress = StepProgress(str(data["step_progress"]).upper())
        task_progress = TaskProgress(str(data["task_progress"]).upper())
        uncertainty_reason = data.get("uncertainty_reason")
        confidence = float(data["confidence"])
        completion_is_inconsistent = (
            _completion_contradicted(evidence)
            or _action_cannot_complete_step(step.step, action_type)
            or _expectation_contradicted(
                step.expectation,
                str(data["after_ui_summary"]),
                evidence,
            )
            or confidence < 0.5
            or "expected completion is not met" in str(data.get("uncertainty_reason") or "").lower()
        )
        if step_progress == StepProgress.STEP_COMPLETED and completion_is_inconsistent:
            step_progress = StepProgress.IN_PROGRESS
            if task_progress == TaskProgress.TASK_COMPLETED:
                task_progress = TaskProgress.TASK_IN_PROGRESS
            uncertainty_reason = (
                uncertainty_reason
                or "Observer evidence contradicts its STEP_COMPLETED judgment"
            )
        return ObservationResult(
            observation_id=str(uuid4()),
            action_id=action_id,
            before_ui_summary=str(data["before_ui_summary"]),
            after_ui_summary=str(data["after_ui_summary"]),
            action_result=ActionResult(str(data["action_result"]).upper()),
            ui_changed=bool(data["ui_changed"]),
            step_progress=step_progress,
            task_progress=task_progress,
            evidence=evidence,
            confidence=confidence,
            uncertainty_reason=uncertainty_reason,
        )


EcoExecutorAdapter = DeviceExecutorAdapter
EcoObserverAdapter = DeviceObserverAdapter
