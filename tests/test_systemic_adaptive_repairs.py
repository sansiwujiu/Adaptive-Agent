import asyncio
import unittest

from adaptive.cli import _request_cloud_plan
from adaptive.connectivity import ConnectivityConfig, ConnectivityMonitor
from adaptive.execution import repeated_action_block_reason
from adaptive.goal_facts import initialize_goal_facts, update_goal_facts
from adaptive.models import (
    ActionCandidate,
    ActionResult,
    CloudPlan,
    Controller,
    FailureKind,
    GoalFact,
    ObservationResult,
    PlanStep,
    RiskLevel,
    StepAttempt,
    StepProgress,
    TaskProgress,
    TaskState,
)
from adaptive.planners import CloudPlanValidator, PlanningFailure


def _step(step_id: str, text: str) -> PlanStep:
    return PlanStep(
        step_id, text, "visible result", [], True, RiskLevel.LOW
    )


def _plan(task: TaskState, steps: list[PlanStep]) -> CloudPlan:
    return CloudPlan(
        plan_id="p1",
        plan_version=1,
        task_id=task.task_id,
        request_id="r1",
        based_on_state_version=task.state_version,
        controller_epoch=task.controller_epoch,
        steps=steps,
    )


class GoalFactTests(unittest.TestCase):
    def test_calendar_target_is_decomposed_into_exact_facts(self):
        facts = initialize_goal_facts(
            "ANDROID_WORLD_TASK",
            "Create the event",
            {
                "task_name": "SimpleCalendarAddOneEvent",
                "year": 2023,
                "month": 10,
                "day": 27,
                "hour": 13,
                "duration_mins": 15,
                "event_title": "Workshop",
                "event_description": "Bring notes",
            },
        )
        self.assertEqual(facts["date"].target_value, "2023-10-27")
        self.assertEqual(facts["title"].target_value, "Workshop")
        self.assertEqual(facts["description"].target_value, "Bring notes")
        self.assertEqual(facts["start_time"].target_value, "13:00")
        self.assertEqual(facts["end_time"].target_value, "13:15")

    def test_android_world_camel_case_goal_creates_toggle_facts(self):
        facts = initialize_goal_facts(
            "ANDROID_WORLD_TASK",
            "Turn off Wi-Fi and turn on Bluetooth",
            {"task_name": "TurnOffWifiAndTurnOnBluetooth"},
        )
        self.assertEqual(facts["wifi"].target_value, "OFF")
        self.assertEqual(facts["bluetooth"].target_value, "ON")

    def test_achieved_fact_is_monotonic(self):
        task = TaskState.new("Turn Wi-Fi off")
        task.goal_facts = {
            "wifi": GoalFact("wifi", "OFF", "OFF", status="ACHIEVED")
        }
        observation = ObservationResult(
            "o1", "a1", "Wi-Fi off", "Wi-Fi enabled", ActionResult.SUCCESS,
            True, StepProgress.IN_PROGRESS, TaskProgress.TASK_IN_PROGRESS,
            ["Wi-Fi is enabled"], 1.0,
        )
        update_goal_facts(task, observation, _step("s1", "Open Bluetooth"))
        self.assertEqual(task.goal_facts["wifi"].status, "ACHIEVED")
        self.assertEqual(task.goal_facts["wifi"].observed_value, "OFF")

    def test_replanning_validation_does_not_erase_achieved_fact(self):
        task = TaskState.new("Turn Wi-Fi off and Bluetooth on")
        task.goal_facts = {
            "wifi": GoalFact("wifi", "OFF", "OFF", status="ACHIEVED"),
            "bluetooth": GoalFact("bluetooth", "ON"),
            "title": GoalFact("title", "Workshop", "Workshop", status="ACHIEVED"),
            "description": GoalFact(
                "description", "Bring notes", "Bring notes", status="ACHIEVED"
            ),
        }
        plan = _plan(task, [_step("s1", "Tap the Bluetooth switch to turn it on")])
        valid, _ = CloudPlanValidator.validate(
            plan, task, "r1", first_step_preconditions_met=True
        )
        self.assertTrue(valid)
        self.assertEqual(task.goal_facts["wifi"].status, "ACHIEVED")
        self.assertEqual(task.goal_facts["title"].observed_value, "Workshop")
        self.assertEqual(
            task.goal_facts["description"].observed_value, "Bring notes"
        )

    def test_plan_cannot_reverse_achieved_fact(self):
        task = TaskState.new("Turn Wi-Fi off and Bluetooth on")
        task.goal_facts = {
            "wifi": GoalFact("wifi", "OFF", "OFF", status="ACHIEVED")
        }
        plan = _plan(task, [_step("s1", "Turn Wi-Fi on")])
        valid, reason = CloudPlanValidator.validate(
            plan, task, "r1", first_step_preconditions_met=True
        )
        self.assertFalse(valid)
        self.assertEqual(reason, "PLAN_GOAL_CONFLICT")

    def test_plan_cannot_disable_confirmed_bluetooth(self):
        task = TaskState.new("Turn Bluetooth on")
        task.goal_facts = {
            "bluetooth": GoalFact(
                "bluetooth", "ON", "ON", status="ACHIEVED"
            )
        }
        valid, reason = CloudPlanValidator.validate(
            _plan(task, [_step("s1", "Turn Bluetooth off")]),
            task,
            "r1",
            first_step_preconditions_met=True,
        )
        self.assertFalse(valid)
        self.assertEqual(reason, "PLAN_GOAL_CONFLICT")


class ExecutionRepairTests(unittest.TestCase):
    def test_third_identical_in_progress_action_is_blocked(self):
        task = TaskState.new("Open Settings")
        task.current_step_attempts = [
            StepAttempt("CLICK", {"coordinate": [10, 20]}, "A", "A", "IN_PROGRESS", False),
            StepAttempt("CLICK", {"coordinate": [10, 20]}, "A", "A", "IN_PROGRESS", False),
        ]
        candidate = ActionCandidate(
            "a3", "CLICK", {"coordinate": [10, 20]}, "Settings", [],
            task.state_version, task.controller_epoch, "p1", 1, RiskLevel.LOW,
        )
        self.assertEqual(
            repeated_action_block_reason(task, candidate),
            "REPEATED_IDENTICAL_ACTION_WITHOUT_PROGRESS",
        )

    def test_future_control_need_not_be_visible_during_plan_validation(self):
        task = TaskState.new("Open Settings and enable Bluetooth")
        plan = _plan(
            task,
            [
                _step("s1", "Open Settings"),
                _step("s2", "Tap the Bluetooth switch to turn it on"),
            ],
        )
        valid, reason = CloudPlanValidator.validate(
            plan, task, "r1", first_step_preconditions_met=True
        )
        self.assertTrue(valid, reason)


class _InvalidPlanner:
    def request_plan(self, task, context):
        raise PlanningFailure(
            FailureKind.PLAN_RESPONSE_INVALID, "response has no JSON object"
        )


class FailureClassificationTests(unittest.TestCase):
    def test_invalid_json_does_not_report_network_unavailable(self):
        task = TaskState.new("Open Settings")
        monitor = ConnectivityMonitor()
        request_id, plan, cloud_reachable = asyncio.run(_request_cloud_plan(
            _InvalidPlanner(), monitor, task
        ))
        self.assertIsNone(request_id)
        self.assertIsNone(plan)
        self.assertTrue(cloud_reachable)
        self.assertEqual(
            task.last_failure_kind, FailureKind.PLAN_RESPONSE_INVALID.value
        )
        self.assertNotEqual(monitor.snapshot().status.value, "OFFLINE")

    def test_connection_errors_reach_offline_only_at_threshold(self):
        monitor = ConnectivityMonitor(
            ConnectivityConfig(offline_failure_threshold=3)
        )
        for index in range(2):
            state = monitor.record_plan_result(
                f"r{index}",
                success=False,
                latency_ms=1,
                connection_failed=True,
            )
            self.assertNotEqual(state.status.value, "OFFLINE")
        state = monitor.record_plan_result(
            "r2", success=False, latency_ms=1, connection_failed=True
        )
        self.assertEqual(state.status.value, "OFFLINE")


if __name__ == "__main__":
    unittest.main()
