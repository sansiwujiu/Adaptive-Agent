"""Action-level safety gate and one-shot confirmation tokens."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from uuid import uuid4

from .models import (
    ActionCandidate,
    ActionStatus,
    NetworkStatus,
    RiskLevel,
    SafetyDecision,
    SafetyDecisionType,
    TaskState,
)
from .storage import SQLiteStateStore


HIGH_RISK_ACTIONS = {
    "SEND_MESSAGE", "SEND_EMAIL", "DELETE", "DELETE_FILE", "PAY", "TRANSFER",
    "SUBMIT", "PUBLISH", "CREATE_SHARED_EVENT", "CREATE_CONTACT",
}
MEDIUM_RISK_ACTIONS = {
    "SAVE_DRAFT", "DOWNLOAD", "MODIFY_SETTING", "SAVE_LOCAL_EVENT", "MODIFY_LOCAL_DATA",
}


@dataclass
class _Confirmation:
    token: str
    signature: str
    expires_at: datetime
    used: bool = False


class SafetyManager:
    def __init__(self, store: SQLiteStateStore, confirmation_ttl_seconds: int = 120):
        self.store = store
        self.confirmation_ttl_seconds = confirmation_ttl_seconds
        self._confirmations: dict[str, _Confirmation] = {}

    @staticmethod
    def classify(action_type: str, persistent_side_effect: bool = False) -> tuple[RiskLevel, bool]:
        normalized = action_type.upper()
        if normalized in HIGH_RISK_ACTIONS:
            return RiskLevel.HIGH, True
        if normalized in MEDIUM_RISK_ACTIONS:
            return RiskLevel.MEDIUM, bool(persistent_side_effect)
        return RiskLevel.LOW, False

    @staticmethod
    def _signature(candidate: ActionCandidate) -> str:
        material = {
            "action_type": candidate.action_type,
            "target_ref": candidate.target_ref,
            "parameters": candidate.parameters,
            "plan_version": candidate.plan_version,
            "controller_epoch": candidate.controller_epoch,
            "state_version": candidate.based_on_state_version,
        }
        return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def issue_confirmation(self, candidate: ActionCandidate) -> str:
        token = str(uuid4())
        self._confirmations[token] = _Confirmation(
            token=token,
            signature=self._signature(candidate),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=self.confirmation_ttl_seconds),
        )
        return token

    def _consume_valid_confirmation(self, token: Optional[str], candidate: ActionCandidate) -> bool:
        if not token or token not in self._confirmations:
            return False
        confirmation = self._confirmations[token]
        now = datetime.now(timezone.utc)
        valid = not confirmation.used and now <= confirmation.expires_at and confirmation.signature == self._signature(candidate)
        if valid:
            confirmation.used = True
        return valid

    def assess(
        self,
        task: TaskState,
        candidate: ActionCandidate,
        network_status: NetworkStatus,
        *,
        ui_preconditions_met: bool,
        confirmation_token: Optional[str] = None,
        privacy_allowed: bool = True,
    ) -> SafetyDecision:
        decision = SafetyDecisionType.ALLOW
        reason = "ALLOW"
        required: list[str] = []
        token: Optional[str] = None

        if task.orchestrator_state.value in {"HANDOVER", "SYNC", "SAFE_WAIT", "COMPLETED", "ABORTED"}:
            decision, reason = SafetyDecisionType.BLOCK, "ORCHESTRATOR_NOT_EXECUTABLE"
        elif candidate.controller_epoch != task.controller_epoch or candidate.plan_version != task.plan_version:
            decision, reason = SafetyDecisionType.BLOCK, "STALE_CONTROL_OR_PLAN_VERSION"
        elif candidate.based_on_state_version != task.state_version:
            decision, reason = SafetyDecisionType.BLOCK, "STALE_STATE_VERSION"
        elif not ui_preconditions_met:
            decision, reason = SafetyDecisionType.BLOCK, "PRECONDITIONS_NOT_MET"
        elif not privacy_allowed:
            decision, reason = SafetyDecisionType.BLOCK, "PRIVACY_POLICY_BLOCK"
        elif candidate.ledger_required:
            duplicates = self.store.find_equivalent_actions(task.task_id, candidate.semantic_key or "")
            if any(x.status in {ActionStatus.CONFIRMED, ActionStatus.ISSUED, ActionStatus.UNKNOWN} for x in duplicates):
                decision, reason = SafetyDecisionType.SAFE_WAIT, "POSSIBLE_DUPLICATE_SIDE_EFFECT"
                required = ["VERIFY_EXISTING_ACTION_RESULT"]

        effective_network = NetworkStatus.DEGRADED if network_status == NetworkStatus.RECOVERING else network_status
        if decision == SafetyDecisionType.ALLOW and candidate.risk_level == RiskLevel.MEDIUM:
            if effective_network == NetworkStatus.OFFLINE and not (candidate.reversible and candidate.explicitly_authorized):
                decision, reason = SafetyDecisionType.SAFE_WAIT, "MEDIUM_RISK_OFFLINE_NOT_AUTHORIZED"
                required = ["NETWORK_STABLE_OR_EXPLICIT_AUTHORIZATION"]
            elif effective_network == NetworkStatus.DEGRADED and not candidate.reversible:
                decision, reason = SafetyDecisionType.SAFE_WAIT, "MEDIUM_RISK_NOT_REVERSIBLE"
                required = ["REVERSIBILITY_CHECK"]
        if decision == SafetyDecisionType.ALLOW and candidate.risk_level == RiskLevel.HIGH:
            if effective_network == NetworkStatus.OFFLINE:
                decision, reason = SafetyDecisionType.SAFE_WAIT, "HIGH_RISK_OFFLINE"
                required = ["NETWORK_STABLE"]
            elif effective_network == NetworkStatus.DEGRADED:
                decision, reason = SafetyDecisionType.SAFE_WAIT, "HIGH_RISK_DEGRADED"
                required = ["NETWORK_STABLE"]
            elif not candidate.cloud_reviewed and not self._consume_valid_confirmation(confirmation_token, candidate):
                decision, reason = SafetyDecisionType.REQUIRE_CONFIRMATION, "HIGH_RISK_CONFIRMATION_REQUIRED"
                token = self.issue_confirmation(candidate)
                required = ["USER_CONFIRMATION"]

        return SafetyDecision(
            decision_id=str(uuid4()),
            action_id=candidate.action_id,
            decision=decision,
            reason_code=reason,
            required_conditions=required,
            confirmation_token=token,
            based_on_state_version=task.state_version,
            controller_epoch=task.controller_epoch,
            expires_at=(datetime.now(timezone.utc) + timedelta(seconds=self.confirmation_ttl_seconds)).isoformat() if token else None,
        )
