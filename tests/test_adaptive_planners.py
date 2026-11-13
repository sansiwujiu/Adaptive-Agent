import unittest
from unittest.mock import Mock, patch
import json

from adaptive.models import TaskState
from adaptive.planners import CloudPlannerClient, MiniPlannerClient, cloud_plan_from_dict


class CloudPlanParsingTest(unittest.TestCase):
    def valid_plan(self):
        return {
            "plan_id": "p1",
            "plan_version": 1,
            "task_id": "t1",
            "request_id": "r1",
            "based_on_state_version": 2,
            "controller_epoch": 3,
            "plan_scope": "FULL_REMAINING_TASK",
            "plan_source": "CLOUD",
            "steps": [{
                "step_id": "s1",
                "step": "Open Settings",
                "expectation": "Settings is visible",
                "preconditions": ["Launcher visible"],
                "offline_allowed": True,
                "risk_level": "LOW",
                "status": "PENDING",
            }],
            "created_at": "2026-01-01T00:00:00Z",
        }

    def test_requires_all_versioning_fields(self):
        value = self.valid_plan()
        del value["created_at"]
        with self.assertRaises(ValueError):
            cloud_plan_from_dict(value)

    def test_model_timestamp_is_replaced_by_client_receive_time(self):
        value = self.valid_plan()
        value["created_at"] = "2025-01-01T00:00:00Z"
        plan = cloud_plan_from_dict(value)
        self.assertNotEqual(plan.created_at, value["created_at"])
        self.assertIn("+00:00", plan.created_at)

    def test_cloud_source_is_mandatory(self):
        value = self.valid_plan()
        value["plan_source"] = "LOCAL"
        with self.assertRaises(ValueError):
            cloud_plan_from_dict(value)

    def test_cloud_source_normalizes_case_and_whitespace(self):
        value = self.valid_plan()
        value["plan_source"] = " cloud "
        plan = cloud_plan_from_dict(value)
        self.assertEqual(plan.plan_source.value, "CLOUD")

    def test_planner_name_is_not_accepted_as_cloud_source(self):
        value = self.valid_plan()
        value["plan_source"] = "semantic_planner_v1"
        with self.assertRaisesRegex(ValueError, "semantic_planner_v1"):
            cloud_plan_from_dict(value)

    def test_prompt_defines_cloud_source_as_an_exact_enum(self):
        task = TaskState.new("Open the Settings app.")
        prompt = CloudPlannerClient._prompt(task, "request-1", {})
        self.assertIn('plan_source: exact string "CLOUD"', prompt)
        self.assertIn('Never return values such as "semantic_planner_v1"', prompt)

    def test_prompt_requires_a_complete_remaining_cloud_plan(self):
        task = TaskState.new("Create a contact and save it.")
        prompt = CloudPlannerClient._prompt(task, "request-1", {})
        self.assertIn('plan_scope: exact string "FULL_REMAINING_TASK"', prompt)
        self.assertIn("full ordered sequence of all remaining semantic GUI steps", prompt)
        self.assertIn("not rolling one-step planning", prompt)
        self.assertIn("completes the entire user goal", prompt)

    def test_prompt_does_not_anchor_cloud_plan_to_an_example_step_count(self):
        task = TaskState.new("Create a contact and save it.")
        prompt = CloudPlannerClient._prompt(task, "request-1", {})
        self.assertIn("First determine N", prompt)
        self.assertIn("no default, preferred, minimum target, or fixed example length", prompt)
        self.assertIn("Return exactly N step objects", prompt)
        self.assertIn("type contract, not an example plan", prompt)
        self.assertNotIn('"steps": [', prompt)
        self.assertNotIn('"step_id": "a unique step id"', prompt)

    def test_prompt_forbids_observation_only_cloud_steps(self):
        task = TaskState.new("Open Settings")
        prompt = CloudPlannerClient._prompt(task, "request-1", {})
        self.assertIn("Every step must request an executable GUI action or input", prompt)
        self.assertIn('merge "locate then tap"', prompt)
        self.assertIn("must never act merely to verify state", prompt)

    def test_prompt_requires_safe_transition_out_of_open_panels(self):
        task = TaskState.new("Change two settings")
        task.ui_semantics = "Internet panel is open and Wi-Fi is off"
        prompt = CloudPlannerClient._prompt(task, "request-1", {})
        self.assertIn("exact surface described by current UI", prompt)
        self.assertIn("semantics. When a modal", prompt)
        self.assertIn("modal dialog, pop-up, sheet, or panel", prompt)
        self.assertIn("Done, Close, Back", prompt)

    def test_rejects_rolling_cloud_plan_scope(self):
        value = self.valid_plan()
        value["plan_scope"] = "NEXT_STEP_ONLY"
        with self.assertRaisesRegex(ValueError, "FULL_REMAINING_TASK"):
            cloud_plan_from_dict(value)

    def test_rejects_string_preconditions(self):
        value = self.valid_plan()
        value["steps"][0]["preconditions"] = "Launcher visible"
        with self.assertRaisesRegex(ValueError, "array of strings"):
            cloud_plan_from_dict(value)

    def test_rejects_observation_only_cloud_step(self):
        value = self.valid_plan()
        value["steps"][0]["step"] = "Verify the Bluetooth toggle is on"
        with self.assertRaisesRegex(ValueError, "observation-only"):
            cloud_plan_from_dict(value)

    def test_rejects_no_gui_action_cloud_step(self):
        value = self.valid_plan()
        value["steps"][0]["step"] = (
            "No GUI action is required; the task is already complete"
        )
        with self.assertRaisesRegex(ValueError, "observation-only"):
            cloud_plan_from_dict(value)

    def test_prompt_requires_typed_precondition_array(self):
        task = TaskState.new("Open Settings")
        prompt = CloudPlannerClient._prompt(task, "request-1", {})
        self.assertIn("preconditions: JSON array", prompt)
        self.assertIn("never a single string", prompt)

class MiniPlannerValidationTest(unittest.TestCase):
    def valid_result(self):
        return {
            "status": "READY",
            "instruction": "Tap the Search settings bar",
            "preconditions": ["Settings is open"],
            "success_criteria": ["Search field is focused"],
            "constraints": ["Do not leave Settings"],
            "blocked_reason": None,
        }

    def test_rejects_abstract_action_label(self):
        value = self.valid_result()
        value["instruction"] = "SEARCH_FOR_ITEM"
        with self.assertRaisesRegex(ValueError, "action label"):
            MiniPlannerClient._validated_result(value)

    def test_rejects_non_executable_narrative(self):
        value = self.valid_result()
        value["instruction"] = "Find Battery Saver"
        with self.assertRaisesRegex(ValueError, "interaction verb"):
            MiniPlannerClient._validated_result(value)

    def test_accepts_concrete_single_interaction(self):
        result = MiniPlannerClient._validated_result(self.valid_result())
        self.assertEqual(result.instruction, "Tap the Search settings bar")

    def test_prompt_keeps_ui_observations_subordinate_to_user_goal(self):
        task = TaskState.new("Open the Settings app")
        task.ui_semantics = "Joplin icon is visible"
        prompt = MiniPlannerClient._prompt(task, ["OPEN_SPECIFIC_APP"])
        self.assertIn("complete user goal is authoritative", prompt)
        self.assertIn("Current UI semantics are observations only", prompt)
        self.assertIn("Never open or interact with an unrelated visible app", prompt)
        self.assertIn("Open the Settings app", prompt)

    def test_target_app_guard_rejects_unrelated_visible_app(self):
        task = TaskState.new(
            "Open the Settings app", key_variables={"app_name": "settings"}
        )
        result = MiniPlannerClient._validated_result(self.valid_result())
        result.instruction = 'Tap the blue "J" app'
        with self.assertRaisesRegex(ValueError, "unrelated to target app"):
            MiniPlannerClient._validate_goal_alignment(result, task)

    def test_target_app_guard_allows_navigation_to_app_drawer(self):
        task = TaskState.new(
            "Open the Settings app", key_variables={"app_name": "settings"}
        )
        result = MiniPlannerClient._validated_result(self.valid_result())
        result.instruction = "Swipe up to open the app drawer"
        MiniPlannerClient._validate_goal_alignment(result, task)

    def test_target_app_guard_allows_direct_target_interaction(self):
        task = TaskState.new(
            "Open the Settings app", key_variables={"app_name": "settings"}
        )
        result = MiniPlannerClient._validated_result(self.valid_result())
        result.instruction = "Tap the Settings app icon"
        MiniPlannerClient._validate_goal_alignment(result, task)

    def test_target_app_guard_allows_visible_control_inside_open_target_app(self):
        task = TaskState.new(
            "Open Settings and select Battery",
            key_variables={"app_name": "Settings"},
        )
        task.ui_semantics = (
            "Settings app is open, displaying the main Settings menu with the "
            "Battery option visible"
        )
        result = MiniPlannerClient._validated_result(self.valid_result())
        result.instruction = "Tap on the Battery option"
        MiniPlannerClient._validate_goal_alignment(result, task)

    def test_target_app_guard_rejects_control_absent_from_open_target_app(self):
        task = TaskState.new(
            "Open Settings and select Battery",
            key_variables={"app_name": "Settings"},
        )
        task.ui_semantics = (
            "Settings app is open, displaying the main Settings menu with the "
            "Battery option visible"
        )
        result = MiniPlannerClient._validated_result(self.valid_result())
        result.instruction = "Tap Phone"
        with self.assertRaisesRegex(ValueError, "unrelated to target app"):
            MiniPlannerClient._validate_goal_alignment(result, task)

    def test_target_app_icon_on_launcher_does_not_count_as_open(self):
        task = TaskState.new(
            "Open the Settings app", key_variables={"app_name": "Settings"}
        )
        task.ui_semantics = (
            "Home screen with Settings, Phone, and Gmail app icons visible"
        )
        result = MiniPlannerClient._validated_result(self.valid_result())
        result.instruction = "Tap Phone"
        with self.assertRaisesRegex(ValueError, "unrelated to target app"):
            MiniPlannerClient._validate_goal_alignment(result, task)

    def test_rejected_candidates_are_never_returned_after_retry_exhaustion(self):
        unrelated = self.valid_result()
        unrelated["instruction"] = "Tap Phone"
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "choices": [{"message": {"content": json.dumps(unrelated)}}]
        }
        task = TaskState.new(
            "Open the Settings app", key_variables={"app_name": "Settings"}
        )
        planner = MiniPlannerClient(
            "http://local-planner.test/v1/chat/completions", max_retries=3
        )

        with patch("adaptive.planners.requests.post", return_value=response) as post:
            with self.assertRaisesRegex(
                RuntimeError, "did not return valid JSON after 3 attempts"
            ):
                planner.plan(task, ["OPEN_SPECIFIC_APP"])

        self.assertEqual(post.call_count, 3)

if __name__ == "__main__":
    unittest.main()
