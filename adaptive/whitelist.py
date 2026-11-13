"""User-maintained local-planning whitelist."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml


@dataclass
class WhitelistRule:
    task_type: str
    enabled: bool = True
    required_parameters: list[str] = field(default_factory=list)
    goal_patterns: list[str] = field(default_factory=list)
    allowed_actions: list[str] = field(default_factory=list)
    max_risk_level: str = "LOW"
    allow_compound_goal: bool = False
    task_names: list[str] = field(default_factory=list)


@dataclass
class WhitelistDecision:
    allowed: bool
    reason: str
    rule: Optional[WhitelistRule] = None


class TaskWhitelist:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.rules: dict[str, WhitelistRule] = {}
        self.reload()

    def reload(self) -> None:
        if not self.path.exists():
            raise FileNotFoundError(f"Whitelist file not found: {self.path}")
        data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        version = data.get("version")
        if version != 1:
            raise ValueError(f"Unsupported whitelist version: {version!r}")
        rules: dict[str, WhitelistRule] = {}
        for raw in data.get("tasks", []):
            rule = WhitelistRule(**raw)
            if rule.task_type in rules:
                raise ValueError(f"Duplicate whitelist task_type: {rule.task_type}")
            rules[rule.task_type] = rule
        self.rules = rules

    def evaluate(self, task_type: str, full_goal: str, parameters: dict[str, Any]) -> WhitelistDecision:
        rule = self.rules.get(task_type)
        if rule is None or not rule.enabled:
            return WhitelistDecision(False, "TASK_TYPE_NOT_WHITELISTED")
        missing = [name for name in rule.required_parameters if parameters.get(name) in (None, "")]
        if missing:
            return WhitelistDecision(False, f"MISSING_REQUIRED_PARAMETERS:{','.join(missing)}", rule)
        if rule.task_names:
            task_name = str(parameters.get("task_name", ""))
            if task_name not in rule.task_names:
                return WhitelistDecision(False, "TASK_NAME_NOT_WHITELISTED", rule)
        if not rule.allow_compound_goal and re.search(r"(?:\band\b|\bthen\b|[;,]|并且|然后|再)", full_goal, re.I):
            return WhitelistDecision(False, "COMPOUND_GOAL_NOT_ALLOWED", rule)
        if rule.goal_patterns and not any(re.fullmatch(pattern, full_goal.strip(), re.I) for pattern in rule.goal_patterns):
            return WhitelistDecision(False, "FULL_GOAL_PATTERN_MISMATCH", rule)
        return WhitelistDecision(True, "ALLOWED", rule)
