import tempfile
import unittest
from contextlib import chdir
from datetime import datetime, timedelta, timezone
from pathlib import Path

from adaptive.models import (
    CloudPlan,
    Controller,
    NetworkState,
    NetworkStatus,
    PlanStep,
    RiskLevel,
    StepStatus,
    TaskState,
)
from adaptive.runtime import AdaptiveRuntime, DEFAULT_DATABASE_PATH, RuntimeConfig
from adaptive.planners import MiniPlannerResult
from adaptive.storage import SQLiteStateStore
from config import load_config


class _UnusedMiniPlanner:
    def plan(self, task, allowed_actions):
        raise AssertionError("not expected")


class _OneStepMiniPlanner:
    def plan(self, task, allowed_actions):
        return MiniPlannerResult(
            status="READY",
            instruction="Tap the next locally visible target",
            preconditions=["Target is visible"],
            success_criteria=["The next UI is visible"],
            constraints=["Use one low-risk action"],
        )

    @staticmethod
    def to_step(result, task, subgoal_id=None):
        from adaptive.planners import MiniPlannerClient

        return MiniPlannerClient.to_step(result, task, subgoal_id)


class AdaptiveRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        whitelist = root / "whitelist.yaml"
        whitelist.write_text(
            """
version: 1
tasks:
  - task_type: OPEN_SPECIFIC_APP
    required_parameters: [app_name]
    goal_patterns: ['Open Settings']
    allowed_actions: [OPEN_APP, TAP]
    max_risk_level: LOW
""".strip(),
            encoding="utf-8",
        )
        self.runtime = AdaptiveRuntime(
            RuntimeConfig(str(root / "state.sqlite3"), str(whitelist)), _UnusedMiniPlanner()
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_renamed_default_database_uses_existing_legacy_state_until_new_file_exists(self):
        config = load_config()
        config.get_adaptive_config()["whitelist_path"] = str(
            Path(self.tmp.name, "whitelist.yaml").resolve()
        )
        with chdir(self.tmp.name):
            with tempfile.TemporaryDirectory(dir=Path.cwd()) as fresh_directory:
                with chdir(fresh_directory):
                    fresh_runtime = AdaptiveRuntime.from_config_loader(config)
                    self.assertEqual(fresh_runtime.store.path, Path(DEFAULT_DATABASE_PATH))

            legacy_path = Path("data/ecoagent_state.sqlite3")
            task = SQLiteStateStore(legacy_path).create_task(TaskState.new("Open Settings"))
            runtime = AdaptiveRuntime.from_config_loader(config)
            self.assertEqual(runtime.store.path, legacy_path)
            self.assertEqual(runtime.store.load_task(task.task_id).user_goal, "Open Settings")
            self.assertFalse(Path(DEFAULT_DATABASE_PATH).exists())

            SQLiteStateStore(DEFAULT_DATABASE_PATH)
            runtime = AdaptiveRuntime.from_config_loader(config)
            self.assertEqual(runtime.store.path, Path(DEFAULT_DATABASE_PATH))

    def test_offline_start_enters_local_only_after_admission(self):
        task = self.runtime.initialize_task(
            "Open Settings",
            task_type="OPEN_SPECIFIC_APP",
            key_variables={"app_name": "Settings"},
            ui_semantics="Launcher",
            screenshot_ref="screen.png",
            cloud_available=False,
        )
        network = NetworkState(
            status=NetworkStatus.OFFLINE,
            observation_valid=True,
            valid_until=(datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat(),
        )
        allowed, reasons = self.runtime.activate_offline_start(
            task,
            network,
            task_type="OPEN_SPECIFIC_APP",
            ui_observable=True,
            cloud_planning_unavailable=True,
        )
        self.assertTrue(allowed, reasons)
        self.assertEqual(task.current_controller, Controller.LOCAL)

    def test_stale_cloud_plan_is_rejected(self):
        task = self.runtime.initialize_task(
            "Open Settings",
            task_type="OPEN_SPECIFIC_APP",
            key_variables={"app_name": "Settings"},
            ui_semantics="Launcher",
            screenshot_ref="screen.png",
            cloud_available=True,
        )
        plan = CloudPlan(
            plan_id="p1",
            plan_version=1,
            task_id=task.task_id,
            request_id="r1",
            based_on_state_version=task.state_version - 1,
            controller_epoch=task.controller_epoch,
            steps=[PlanStep("s1", "Open Settings", "Settings visible", [], True, RiskLevel.LOW)],
        )
        valid, reason = self.runtime.accept_cloud_plan(
            task, plan, "r1", first_step_preconditions_met=True
        )
        self.assertFalse(valid)
        self.assertEqual(reason, "PLAN_SCHEMA_INVALID")

    def test_complete_cloud_plan_is_durably_cached_on_device(self):
        task = self.runtime.initialize_task(
            "Open Settings and open Display",
            task_type="OPEN_SPECIFIC_APP",
            key_variables={"app_name": "Settings"},
            ui_semantics="Launcher",
            screenshot_ref="screen.png",
            cloud_available=True,
        )
        steps = [
            PlanStep("s1", "Open Settings", "Settings visible", [], True, RiskLevel.LOW),
            PlanStep("s2", "Tap Display", "Display settings visible", [], True, RiskLevel.LOW),
        ]
        plan = CloudPlan(
            plan_id="complete-plan",
            plan_version=1,
            task_id=task.task_id,
            request_id="r1",
            based_on_state_version=task.state_version,
            controller_epoch=task.controller_epoch,
            steps=steps,
        )
        valid, reason = self.runtime.accept_cloud_plan(
            task, plan, "r1", first_step_preconditions_met=True
        )
        self.assertTrue(valid, reason)
        restored = self.runtime.store.load_task(task.task_id)
        self.assertEqual(restored.cached_cloud_plan_id, "complete-plan")
        self.assertEqual(restored.cached_cloud_plan_version, 1)
        self.assertEqual([step.step_id for step in restored.cached_cloud_steps], ["s1", "s2"])

        task.current_step_attempt_count = 2
        task.no_progress_count = 1
        self.runtime.advance_step(task)
        self.assertEqual(task.current_step.step_id, "s2")
        self.assertEqual(task.current_step_attempt_count, 0)
        self.assertEqual(task.no_progress_count, 0)

        # LOCAL planning deliberately replaces only the active plan with one
        # step; it must not erase the last complete cloud-plan snapshot.
        task.orchestrator_state = task.orchestrator_state.LOCAL
        task.current_controller = Controller.LOCAL
        self.runtime.mini_planner = _OneStepMiniPlanner()
        self.runtime.create_local_step(task, ["TAP"])
        restored = self.runtime.store.load_task(task.task_id)
        self.assertEqual(len(restored.steps), 1)
        self.assertEqual([step.step_id for step in restored.cached_cloud_steps], ["s1", "s2"])

    def test_non_complete_cloud_plan_scope_is_rejected(self):
        task = self.runtime.initialize_task(
            "Open Settings",
            task_type="OPEN_SPECIFIC_APP",
            key_variables={"app_name": "Settings"},
            ui_semantics="Launcher",
            screenshot_ref="screen.png",
            cloud_available=True,
        )
        plan = CloudPlan(
            plan_id="rolling-plan",
            plan_version=1,
            task_id=task.task_id,
            request_id="r1",
            based_on_state_version=task.state_version,
            controller_epoch=task.controller_epoch,
            steps=[PlanStep("s1", "Open Settings", "Settings visible", [], True, RiskLevel.LOW)],
            plan_scope="NEXT_STEP_ONLY",
        )
        valid, reason = self.runtime.accept_cloud_plan(
            task, plan, "r1", first_step_preconditions_met=True
        )
        self.assertFalse(valid)
        self.assertEqual(reason, "PLAN_SCHEMA_INVALID")


if __name__ == "__main__":
    unittest.main()
