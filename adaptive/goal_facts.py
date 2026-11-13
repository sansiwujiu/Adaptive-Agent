"""Structured goal facts derived from task parameters and direct observations."""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta
from typing import Any

from .models import GoalFact, ObservationResult, PlanStep, TaskState, utc_now


def _put(facts: dict[str, GoalFact], key: str, value: Any) -> None:
    if value not in (None, ""):
        facts[key] = GoalFact(key=key, target_value=value)


def _requested_toggle_state(text: str, label_pattern: str) -> str | None:
    """Read the state attached to one toggle without crossing into another clause."""
    off = rf"(?:turn|switch|set)\s+(?:the\s+)?(?:{label_pattern})\s+(?:off|disabled)|(?:disable|turn\s+off)\s+(?:the\s+)?(?:{label_pattern})|(?:{label_pattern})\s+(?:off|disabled)"
    on = rf"(?:turn|switch|set)\s+(?:the\s+)?(?:{label_pattern})\s+(?:on|enabled)|(?:enable|turn\s+on)\s+(?:the\s+)?(?:{label_pattern})|(?:{label_pattern})\s+(?:on|enabled)"
    if re.search(off, text, re.I):
        return "OFF"
    if re.search(on, text, re.I):
        return "ON"
    return None


def initialize_goal_facts(
    task_type: str, goal: str, parameters: dict[str, Any]
) -> dict[str, GoalFact]:
    """Create stable target facts without relying on screenshots or coordinates."""
    facts: dict[str, GoalFact] = {}
    task_name = str(parameters.get("task_name", ""))
    # AndroidWorld task names are CamelCase (for example
    # TurnOffWifiAndTurnOnBluetooth).  Split them before semantic parsing so
    # facts come from the benchmark goal rather than from task-specific rules.
    normalized_task_name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", task_name)
    combined = f"{normalized_task_name} {goal}".lower()

    if "wifi" in combined or "wi-fi" in combined:
        _put(facts, "wifi", _requested_toggle_state(combined, r"wi[- ]?fi"))
    if "bluetooth" in combined:
        _put(facts, "bluetooth", _requested_toggle_state(combined, r"bluetooth"))

    _put(facts, "app_open", parameters.get("app_name"))

    if all(parameters.get(name) is not None for name in ("year", "month", "day")):
        year, month, day = (int(parameters[name]) for name in ("year", "month", "day"))
        _put(facts, "date", f"{year:04d}-{month:02d}-{day:02d}")
    _put(facts, "title", parameters.get("event_title"))
    _put(facts, "description", parameters.get("event_description"))
    if parameters.get("hour") is not None:
        hour = int(parameters["hour"])
        _put(facts, "start_time", f"{hour:02d}:00")
        if parameters.get("duration_mins") is not None:
            end = datetime(2000, 1, 1, hour, 0) + timedelta(
                minutes=int(parameters["duration_mins"])
            )
            _put(facts, "end_time", end.strftime("%H:%M"))
    if any(key in facts for key in ("date", "title", "description", "start_time")):
        _put(facts, "saved", True)
    return facts


def _visible_date_forms(value: str) -> set[str]:
    forms = {value.lower()}
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return forms
    month = calendar.month_name[parsed.month].lower()
    forms.update({f"{month} {parsed.day}", f"{month} {parsed.day}, {parsed.year}"})
    return forms


def _direct_observed_value(key: str, target: Any, visible: str, step: PlanStep) -> Any:
    lowered = visible.lower()
    if key in {"wifi", "bluetooth"}:
        label = "wi-fi" if key == "wifi" else "bluetooth"
        label_pattern = r"wi[- ]?fi" if key == "wifi" else r"bluetooth"
        for value, state_pattern in (
            ("OFF", r"off|disabled"),
            ("ON", r"on|enabled"),
        ):
            if re.search(
                rf"(?:{label_pattern}).{{0,40}}\b(?:{state_pattern})\b|"
                rf"\b(?:{state_pattern})\b.{{0,40}}(?:{label_pattern})",
                lowered,
            ):
                return value
        return None
    if key == "date":
        return target if any(form in lowered for form in _visible_date_forms(str(target))) else None
    if key in {"title", "description", "start_time", "end_time"}:
        return target if str(target).lower() in lowered else None
    if key == "app_open":
        return target if str(target).lower() in lowered and "open" in lowered else None
    if key == "saved":
        return True if re.search(r"\b(saved|created)\b", lowered) else None
    return None


def update_goal_facts(
    task: TaskState,
    observation: ObservationResult,
    step: PlanStep,
) -> None:
    """Update facts only from direct post-action evidence; ACHIEVED is monotonic."""
    visible = " ".join([observation.after_ui_summary, *observation.evidence])
    now = utc_now()
    for fact in task.goal_facts.values():
        if fact.status == "ACHIEVED":
            continue
        observed = _direct_observed_value(fact.key, fact.target_value, visible, step)
        if observed is None:
            continue
        fact.observed_value = observed
        fact.status = "ACHIEVED" if observed == fact.target_value else "VIOLATED"
        fact.evidence = list(observation.evidence) or [observation.after_ui_summary]
        fact.confidence = observation.confidence
        fact.observed_at = now
        fact.state_version = task.state_version
    task.remaining_goal_keys = [
        key for key, fact in task.goal_facts.items() if fact.status != "ACHIEVED"
    ]


def mark_all_officially_achieved(task: TaskState, evidence: str) -> None:
    now = utc_now()
    for fact in task.goal_facts.values():
        fact.observed_value = fact.target_value
        fact.status = "ACHIEVED"
        fact.evidence = [evidence]
        fact.confidence = 1.0
        fact.observed_at = now
        fact.state_version = task.state_version
    task.remaining_goal_keys = []


def confirmed_facts(task: TaskState) -> dict[str, dict[str, Any]]:
    return {
        key: {
            "target_value": fact.target_value,
            "observed_value": fact.observed_value,
            "status": fact.status,
            "evidence": fact.evidence,
            "confidence": fact.confidence,
        }
        for key, fact in task.goal_facts.items()
        if fact.status == "ACHIEVED"
    }
