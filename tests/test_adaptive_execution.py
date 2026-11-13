import tempfile
import unittest
from pathlib import Path

from adaptive.execution import ActionCoordinator, EscalationDetector, ExecutionRecord
from adaptive.models import (
    ActionCandidate,
    ActionResult,
    NetworkStatus,
    RiskLevel,
    SafetyDecisionType,
    TaskState,
    ObservationResult,
    StepProgress,
    TaskProgress,
)
from adaptive.safety import SafetyManager
from adaptive.storage import SQLiteStateStore


class ActionCoordinatorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.tmp.name) / "state.sqlite3")
        self.task = TaskState.new("Open Settings")
        self.task.plan_version = 1
        self.store.create_task(self.task)
        self.coordinator = ActionCoordinator(self.store, SafetyManager(self.store))

    def tearDown(self):
        self.tmp.cleanup()

    def test_observer_failure_settles_action_as_execution_error(self):
        candidate = ActionCandidate(
            action_id="a1",
            action_type="CLICK",
            parameters={"coordinate": [1, 1]},
            target_ref="Settings icon",
            preconditions=[],
            based_on_state_version=self.task.state_version,
            controller_epoch=self.task.controller_epoch,
            plan_id="p1",
            plan_version=1,
            risk_level=RiskLevel.LOW,
        )
        decision = self.coordinator.prepare(
            self.task,
            candidate,
            NetworkStatus.STABLE,
            persistent_side_effect=False,
            ui_preconditions_met=True,
        )
        self.assertEqual(decision.decision, SafetyDecisionType.ALLOW)

        def execute(_):
            return ExecutionRecord("raw", "CLICK", {}, "adb tap", 0, "s", "f", 1, False)

        def observe(_):
            raise RuntimeError("observer down")

        _, observation = self.coordinator.execute_and_observe(
            self.task, candidate, decision, execute, observe
        )
        self.assertEqual(observation.action_result, ActionResult.EXECUTION_ERROR)
        self.assertIsNone(self.task.active_action_id)

    def test_nonzero_adb_exit_overrides_observer_success(self):
        candidate = ActionCandidate(
            action_id="a2",
            action_type="OPEN_APP",
            parameters={"action": "open", "text": "Settings"},
            target_ref="Settings",
            preconditions=[],
            based_on_state_version=self.task.state_version,
            controller_epoch=self.task.controller_epoch,
            plan_id="p1",
            plan_version=1,
            risk_level=RiskLevel.LOW,
        )
        decision = self.coordinator.prepare(
            self.task, candidate, NetworkStatus.STABLE,
            persistent_side_effect=False, ui_preconditions_met=True,
        )

        def execute(_):
            return ExecutionRecord("raw", "OPEN", {}, "adb bad", 252, "s", "f", 1, False)

        def observe(_):
            return ObservationResult(
                "o1", "a2", "Home", "Home", ActionResult.SUCCESS, False,
                StepProgress.STEP_COMPLETED, TaskProgress.TASK_COMPLETED,
                ["incorrect success"], 1.0,
            )

        _, observation = self.coordinator.execute_and_observe(
            self.task, candidate, decision, execute, observe
        )
        self.assertEqual(observation.action_result, ActionResult.EXECUTION_ERROR)
        self.assertEqual(observation.step_progress, StepProgress.STEP_UNKNOWN)
        self.assertIn("252", observation.uncertainty_reason)

    def test_in_progress_counts_semantic_step_attempt_even_when_ui_changes(self):
        candidate = ActionCandidate(
            action_id="a3",
            action_type="CLICK",
            parameters={"coordinate": [1, 1]},
            target_ref="Open the creation form",
            preconditions=[],
            based_on_state_version=self.task.state_version,
            controller_epoch=self.task.controller_epoch,
            plan_id="p1",
            plan_version=1,
            risk_level=RiskLevel.LOW,
        )
        decision = self.coordinator.prepare(
            self.task, candidate, NetworkStatus.STABLE,
            persistent_side_effect=False, ui_preconditions_met=True,
        )

        def execute(_):
            return ExecutionRecord("raw", "CLICK", {}, "adb tap", 0, "s", "f", 1, False)

        def observe(_):
            return ObservationResult(
                "o3", "a3", "Day view", "Create menu", ActionResult.SUCCESS, True,
                StepProgress.IN_PROGRESS, TaskProgress.TASK_IN_PROGRESS,
                ["The UI changed but the form is not open yet"], 1.0,
            )

        self.coordinator.execute_and_observe(
            self.task, candidate, decision, execute, observe
        )

        self.assertEqual(self.task.current_step_attempt_count, 1)
        self.assertEqual(self.task.no_progress_count, 0)

    def test_local_two_incomplete_attempts_request_cloud_even_if_ui_changed(self):
        self.task.current_step_attempt_count = 2
        self.task.no_progress_count = 0
        decision = EscalationDetector(retry_limit=2).decide(
            self.task,
            NetworkStatus.STABLE,
            whitelist_allowed=True,
            ui_recognized=True,
            step_still_applicable=True,
        )
        self.assertEqual(decision["decision"], "REQUEST_CLOUD")
        self.assertEqual(decision["trigger"], "LOCAL_BUDGET_EXHAUSTED")


if __name__ == "__main__":
    unittest.main()
