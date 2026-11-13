import unittest

from adaptive.cli import (
    _apply_observation_to_task,
    _apply_validation_evidence_to_task,
    _task_completion_confirmed,
    _ui_hierarchy_matches,
)
from adaptive.models import (
    ActionResult,
    Controller,
    ObservationResult,
    PlanStep,
    RiskLevel,
    StepProgress,
    TaskProgress,
    TaskState,
)


def _observation(*, step_progress, task_progress):
    return ObservationResult(
        observation_id="o1",
        action_id="a1",
        before_ui_summary="App drawer",
        after_ui_summary="Settings",
        action_result=ActionResult.SUCCESS,
        ui_changed=True,
        step_progress=step_progress,
        task_progress=task_progress,
        evidence=["Settings title"],
        confidence=1.0,
    )


class AdaptiveCompletionTest(unittest.TestCase):
    def test_failed_plan_precondition_refreshes_stale_ui_context(self):
        task = TaskState.new("Create calendar event")
        task.ui_semantics = "Day view for October 27 is visible"
        task.recent_descriptions = [task.ui_semantics]

        _apply_validation_evidence_to_task(
            task,
            ["The latest screenshot shows the October 22 month view."],
        )

        self.assertEqual(
            task.ui_semantics,
            "The latest screenshot shows the October 22 month view.",
        )
        self.assertEqual(task.recent_descriptions[-1], task.ui_semantics)

    def test_latest_observation_updates_local_planner_context(self):
        task = TaskState.new("Open Settings")
        task.ui_semantics = "Launcher"
        task.recent_descriptions = ["Launcher"]
        observation = _observation(
            step_progress=StepProgress.STEP_COMPLETED,
            task_progress=TaskProgress.TASK_IN_PROGRESS,
        )

        _apply_observation_to_task(task, observation)

        self.assertEqual(task.ui_semantics, "Settings")
        self.assertEqual(task.recent_descriptions, ["Launcher", "Settings"])
        self.assertEqual(task.observation_confidence, 1.0)

    def test_ui_hierarchy_matches_exact_settings_toolbar(self):
        xml = """<?xml version='1.0'?><hierarchy><node package='com.android.settings'
        resource-id='com.android.settings:id/collapsing_toolbar'
        content-desc='Battery Saver'/></hierarchy>"""
        matched, missing = _ui_hierarchy_matches(
            xml,
            {
                "package": "com.android.settings",
                "toolbar_content_desc": "Battery Saver",
            },
        )
        self.assertTrue(matched)
        self.assertEqual(missing, [])

    def test_ui_hierarchy_rejects_related_battery_page(self):
        xml = """<?xml version='1.0'?><hierarchy><node package='com.android.settings'
        resource-id='com.android.settings:id/collapsing_toolbar'
        content-desc='Battery'/><node package='com.android.settings'
        resource-id='android:id/title' text='Battery Saver'/></hierarchy>"""
        matched, missing = _ui_hierarchy_matches(
            xml,
            {
                "package": "com.android.settings",
                "toolbar_content_desc": "Battery Saver",
            },
        )
        self.assertFalse(matched)
        self.assertIn("toolbar_content_desc=Battery Saver", missing)

    def setUp(self):
        self.first = PlanStep(
            "s1", "Open drawer", "Drawer visible", [], True, RiskLevel.LOW
        )
        self.last = PlanStep(
            "s2", "Tap Settings", "Settings visible", [], True, RiskLevel.LOW
        )
        self.task = TaskState.new("Open Settings")
        self.task.current_controller = Controller.CLOUD
        self.task.plan_source = Controller.CLOUD
        self.task.plan_status = "VALID"
        self.task.steps = [self.first, self.last]

    def test_explicit_visible_goal_completion_wins_before_plan_exhaustion(self):
        observation = _observation(
            step_progress=StepProgress.STEP_COMPLETED,
            task_progress=TaskProgress.TASK_COMPLETED,
        )
        self.assertTrue(_task_completion_confirmed(self.task, self.first, observation))

    def test_completed_final_cloud_step_does_not_override_unknown_task_progress(self):
        observation = _observation(
            step_progress=StepProgress.STEP_COMPLETED,
            task_progress=TaskProgress.TASK_UNKNOWN,
        )
        self.assertFalse(_task_completion_confirmed(self.task, self.last, observation))

    def test_nonfinal_unknown_step_does_not_finish(self):
        observation = _observation(
            step_progress=StepProgress.STEP_COMPLETED,
            task_progress=TaskProgress.TASK_UNKNOWN,
        )
        self.assertFalse(_task_completion_confirmed(self.task, self.first, observation))

    def test_required_completion_evidence_rejects_related_option(self):
        self.task.key_variables["completion_evidence"] = ["Battery Saver settings page"]
        observation = _observation(
            step_progress=StepProgress.STEP_COMPLETED,
            task_progress=TaskProgress.TASK_COMPLETED,
        )
        observation.after_ui_summary = (
            "Battery page with Battery Saver shown as a selectable option"
        )
        observation.evidence = ["Battery Saver is visible"]
        self.assertFalse(_task_completion_confirmed(self.task, self.last, observation))

    def test_required_completion_evidence_accepts_actual_destination(self):
        self.task.key_variables["completion_evidence"] = ["Battery Saver settings page"]
        observation = _observation(
            step_progress=StepProgress.STEP_COMPLETED,
            task_progress=TaskProgress.TASK_COMPLETED,
        )
        observation.after_ui_summary = "Battery Saver settings page is open"
        self.assertTrue(_task_completion_confirmed(self.task, self.last, observation))

    def test_required_completion_evidence_ignores_quotes_and_spacing(self):
        self.task.key_variables["completion_evidence"] = ["Battery Saver settings page"]
        observation = _observation(
            step_progress=StepProgress.STEP_COMPLETED,
            task_progress=TaskProgress.TASK_COMPLETED,
        )
        observation.after_ui_summary = (
            "The  ‘Battery Saver’   settings page is confirmed as active."
        )
        self.assertTrue(_task_completion_confirmed(self.task, self.last, observation))


if __name__ == "__main__":
    unittest.main()
