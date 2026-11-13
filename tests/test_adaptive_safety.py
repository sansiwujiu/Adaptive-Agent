import tempfile
import unittest
from pathlib import Path

from adaptive.models import (
    ActionCandidate,
    NetworkStatus,
    OrchestratorState,
    RiskLevel,
    SafetyDecisionType,
    TaskState,
)
from adaptive.safety import SafetyManager
from adaptive.storage import SQLiteStateStore


class SafetyManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.tmp.name) / "state.sqlite3")
        self.task = TaskState.new("Send a message")
        self.task.plan_version = 1
        self.task.orchestrator_state = OrchestratorState.CLOUD
        self.store.create_task(self.task)
        self.safety = SafetyManager(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def candidate(self):
        return ActionCandidate(
            action_id="a1",
            action_type="SEND_MESSAGE",
            parameters={"text": "hello"},
            target_ref="CONTACT_1",
            preconditions=[],
            based_on_state_version=self.task.state_version,
            controller_epoch=self.task.controller_epoch,
            plan_id="p1",
            plan_version=1,
            risk_level=RiskLevel.HIGH,
            ledger_required=True,
            semantic_key="send-contact-1",
        )

    def test_high_risk_stable_requires_one_shot_confirmation(self):
        candidate = self.candidate()
        first = self.safety.assess(
            self.task, candidate, NetworkStatus.STABLE, ui_preconditions_met=True
        )
        self.assertEqual(first.decision, SafetyDecisionType.REQUIRE_CONFIRMATION)
        allowed = self.safety.assess(
            self.task,
            candidate,
            NetworkStatus.STABLE,
            ui_preconditions_met=True,
            confirmation_token=first.confirmation_token,
        )
        self.assertEqual(allowed.decision, SafetyDecisionType.ALLOW)
        reused = self.safety.assess(
            self.task,
            candidate,
            NetworkStatus.STABLE,
            ui_preconditions_met=True,
            confirmation_token=first.confirmation_token,
        )
        self.assertEqual(reused.decision, SafetyDecisionType.REQUIRE_CONFIRMATION)

    def test_high_risk_offline_waits_even_if_confirmed(self):
        decision = self.safety.assess(
            self.task, self.candidate(), NetworkStatus.OFFLINE, ui_preconditions_met=True
        )
        self.assertEqual(decision.decision, SafetyDecisionType.SAFE_WAIT)

    def test_cloud_review_can_allow_high_risk_only_on_stable_connection(self):
        candidate = self.candidate()
        candidate.cloud_reviewed = True
        stable = self.safety.assess(
            self.task, candidate, NetworkStatus.STABLE, ui_preconditions_met=True
        )
        self.assertEqual(stable.decision, SafetyDecisionType.ALLOW)
        offline = self.safety.assess(
            self.task, candidate, NetworkStatus.OFFLINE, ui_preconditions_met=True
        )
        self.assertEqual(offline.decision, SafetyDecisionType.SAFE_WAIT)


if __name__ == "__main__":
    unittest.main()
