import unittest
from unittest.mock import patch

from adaptive.adapters import (
    EcoExecutorAdapter,
    EcoObserverAdapter,
    _evidence_list,
    _semantic_action_type,
)
from adaptive.models import PlanStep, RiskLevel, TaskProgress, TaskState


class _FakeEcoAgent:
    def __init__(self):
        self.calls = []

    def _validate_observer_preconditions(self, image, preconditions, ui_semantics=None):
        self.calls.append(("preconditions", image, preconditions, ui_semantics))
        return {"met": True, "confidence": 0.9, "evidence": ["launcher"]}

    def _infer_transition_observation(
        self,
        before_image,
        after_image,
        step,
        expectation,
        task_goal=None,
        remaining_steps=None,
    ):
        self.calls.append(
            (
                "transition",
                before_image,
                after_image,
                step,
                expectation,
                task_goal,
                remaining_steps,
            )
        )
        return {
            "before_ui_summary": "Launcher",
            "after_ui_summary": "Settings",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_COMPLETED",
            "evidence": ["Settings title"],
            "confidence": 0.95,
            "uncertainty_reason": None,
        }


class EcoObserverAdapterTest(unittest.TestCase):
    def test_string_evidence_remains_one_complete_item(self):
        self.assertEqual(
            _evidence_list("Settings title is visible"),
            ["Settings title is visible"],
        )

    def test_self_contradictory_false_precondition_uses_current_ui_semantics(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._validate_observer_preconditions = lambda *args, **kwargs: {
            "met": False,
            "confidence": 1.0,
            "evidence": ["Settings main page is displayed"],
        }
        observer = EcoObserverAdapter(eco_agent)
        met, confidence, evidence = observer.validate_preconditions(
            "image",
            ["Settings main page is displayed"],
            "Settings app is open, showing the main Settings page with options",
        )
        self.assertTrue(met)
        self.assertEqual(confidence, 1.0)
        self.assertIn("Accepted from current UI semantics", evidence)

    def test_negative_evidence_prevents_semantic_precondition_override(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._validate_observer_preconditions = lambda *args, **kwargs: {
            "met": False,
            "confidence": 1.0,
            "evidence": ["Settings main page is not visible"],
        }
        observer = EcoObserverAdapter(eco_agent)
        met, _, _ = observer.validate_preconditions(
            "image",
            ["Settings main page is displayed"],
            "Settings main page",
        )
        self.assertFalse(met)

    def test_negative_evidence_cannot_complete_step(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Home",
            "after_ui_summary": "App drawer; quick settings is not visible",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": [
                "Quick settings panel is not visible.",
                "Notification shade is not visible.",
            ],
            "confidence": 0.95,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep("s1", "Open quick settings", "Panel visible", [], True, RiskLevel.LOW)
        task = TaskState.new("Open Bluetooth settings")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")
        self.assertIn("contradicts", result.uncertainty_reason)

    def test_one_explicit_negative_evidence_item_blocks_completion(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Home",
            "after_ui_summary": "App drawer",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": [
                "Quick Settings panel is not visible.",
                "The after screenshot shows the app drawer, not the notification shade.",
            ],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep("s1", "Swipe down", "Quick Settings visible", [], True, RiskLevel.LOW)
        task = TaskState.new("Open Quick Settings")
        task.steps = [step]
        result = observer.observe("a1", "before", "after", step, task)
        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_unrelated_negative_evidence_does_not_override_target_completion(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Quick Settings with Bluetooth off",
            "after_ui_summary": "Bluetooth tile is highlighted and active",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": [
                "Bluetooth tile is highlighted and active.",
                "Wi-Fi tile is not visible, remaining off.",
            ],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Tap Bluetooth tile",
            "Bluetooth is enabled",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Turn off Wi-Fi and enable Bluetooth")
        task.steps = [step]
        result = observer.observe("a1", "before", "after", step, task)
        self.assertEqual(result.step_progress.value, "STEP_COMPLETED")

    def test_empty_focused_field_does_not_complete_text_entry(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "New Event screen",
            "after_ui_summary": "Title field is active and empty",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["Title field is focused and empty, ready for text input"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Enter Workshop on Campaign in the title field",
            "The title field contains Workshop on Campaign",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Create an event")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_explicitly_unselected_target_does_not_complete_selection(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "October month view",
            "after_ui_summary": "Day view for October 23",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["October 27 is visible but not selected"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Tap October 27",
            "October 27 is selected",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Select a date")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_wrong_destination_page_cannot_complete_step(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Settings main page",
            "after_ui_summary": "Connected devices settings page",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["Connected devices settings page is displayed"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Tap Network & internet",
            "Network & internet settings page is displayed",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Open network settings")
        task.steps = [step]
        result = observer.observe("a1", "before", "after", step, task)
        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_destination_button_does_not_prove_destination_screen_opened(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Calendar day view with a plus button",
            "after_ui_summary": "Calendar day view with Task and Event buttons visible",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": [
                "The Event button is visible and may open the event creation screen"
            ],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Tap the plus or Add Event button",
            "The event creation screen is displayed",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Create an event")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_wrong_named_view_cannot_complete_step(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "October month view",
            "after_ui_summary": "Day view for October 23",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["October 23 day view is displayed"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Tap October 27",
            "The day view for October 27 is displayed",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Select October 27")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_matching_date_without_repeated_year_can_complete_step(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "October month view",
            "after_ui_summary": "Mobile calendar day view for October 27 (Fri)",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["The October 27 day view is displayed"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Tap date 27",
            "The day view for October 27, 2023 is displayed",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Open October 27")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "STEP_COMPLETED")

    def test_equivalent_creation_screen_wording_can_complete_step(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Calendar day view",
            "after_ui_summary": "Simple Calendar Pro New Event creation screen",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["The New Event form is visible"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Tap on the Add Event button",
            "The event creation screen is displayed",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Create an event")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "STEP_COMPLETED")

    def test_empty_field_does_not_complete_text_entry(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "New Event screen",
            "after_ui_summary": "Description field is empty",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["Description field is empty after the action"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Enter the description",
            "Description field displays the requested text",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Create an event")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_different_exact_field_value_cannot_complete_step(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Event editor",
            "after_ui_summary": "Event editor with title Call with Alice",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["A title is visible"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Enter 'Workshop on Campaign' in the Title field",
            "The Title field displays 'Workshop on Campaign'",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Create an event")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task, action_type="TYPE")

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_opening_time_picker_does_not_complete_exact_time_step(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Event editor",
            "after_ui_summary": "Select time dialog currently set to 08:00",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["The time picker is open"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1", "Set the start time to 13:00", "The start time is set to 13:00",
            [], True, RiskLevel.LOW,
        )
        task = TaskState.new("Create an event")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_click_only_focus_cannot_complete_text_entry(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "New Event screen with an empty description field",
            "after_ui_summary": "New Event screen with the description field focused",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["The description appears populated"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Enter 'Meeting notes' in the description field",
            "The description field displays 'Meeting notes'",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Create an event")
        task.steps = [step]

        result = observer.observe(
            "a1", "before", "after", step, task, action_type="CLICK"
        )

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_home_screen_indicator_does_not_prove_notification_shade_opened(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Home screen",
            "after_ui_summary": "Home screen with status bar and a thin vertical bar",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": [
                "A thin vertical bar is visible and may indicate the notification shade is open."
            ],
            "confidence": 0.98,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Swipe down from the top of the screen",
            "The notification shade is visible, showing quick settings icons",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Open Quick Settings")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_visible_quick_settings_tiles_confirm_overlay_opened(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Home screen",
            "after_ui_summary": "Quick Settings panel with Wi-Fi and Bluetooth tiles",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["Quick Settings tiles are visible."],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Swipe down from the top of the screen",
            "The notification shade is visible, showing quick settings icons",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Open Quick Settings")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "STEP_COMPLETED")

    def test_compound_settings_open_expectation_is_not_misparsed_as_page_name(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Home screen",
            "after_ui_summary": "Settings main page is open",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_IN_PROGRESS",
            "evidence": ["Settings main page displays Network & internet"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Tap the Settings app icon",
            "Settings app opens and its main page is displayed",
            [],
            True,
            RiskLevel.LOW,
        )
        task = TaskState.new("Open Settings")
        task.steps = [step]
        result = observer.observe("a1", "before", "after", step, task)
        self.assertEqual(result.step_progress.value, "STEP_COMPLETED")

    def test_opposite_toggle_state_cannot_complete_step(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Bluetooth settings",
            "after_ui_summary": "Bluetooth toggle is in the off position",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_COMPLETED",
            "evidence": ["Use Bluetooth is in the off position"],
            "confidence": 1.0,
            "uncertainty_reason": None,
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep(
            "s1", "Turn Bluetooth on", "Bluetooth is enabled and shows on", [], True, RiskLevel.LOW
        )
        task = TaskState.new("Enable Bluetooth")
        task.steps = [step]
        result = observer.observe("a1", "before", "after", step, task)
        self.assertEqual(result.step_progress.value, "IN_PROGRESS")
        self.assertEqual(result.task_progress.value, "TASK_IN_PROGRESS")

class EcoExecutorAdapterTest(unittest.TestCase):
    def test_type_action_replaces_existing_field_text(self):
        eco_agent = _FakeEcoAgent()
        eco_agent.name = "eco_mai-ui"
        eco_agent._infer_next_action = lambda *args: (
            '<tool_call>{"name":"mobile_use","arguments":'
            '{"action":"type","text":"+10487647593"}}'
            '</tool_call>'
        )
        adapter = EcoExecutorAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Enter +10487647593 into the phone field",
            "The phone field contains +10487647593",
            [],
            True,
            RiskLevel.LOW,
        )
        candidate = adapter.propose(step, "image", TaskState.new("Add contact"))
        self.assertTrue(candidate.parameters["replace_existing"])

        with patch("adaptive.adapters.subprocess.run") as run:
            run.return_value.returncode = 0
            record = adapter.execute(candidate)

        self.assertEqual(record.return_code, 0)
        self.assertEqual(run.call_count, 3)
        self.assertEqual(
            run.call_args_list[0].args[0],
            [
                "adb", "shell", "input", "keycombination",
                "KEYCODE_CTRL_LEFT", "KEYCODE_A",
            ],
        )
        self.assertEqual(
            run.call_args_list[1].args[0],
            ["adb", "shell", "input", "keyevent", "KEYCODE_DEL"],
        )
        self.assertEqual(
            run.call_args_list[2].args[0],
            ["adb", "shell", "input", "text", "+10487647593"],
        )

    def test_explicit_plan_swipe_direction_overrides_inverted_executor_direction(self):
        eco_agent = _FakeEcoAgent()
        eco_agent.name = "eco_mai-ui"
        eco_agent._infer_next_action = lambda *args: (
            '<tool_call>{"name":"mobile_use","arguments":'
            '{"action":"swipe","direction":"up","coordinate":[500,100]}}'
            '</tool_call>'
        )
        adapter = EcoExecutorAdapter(eco_agent)
        step = PlanStep(
            "s1", "Swipe down from the top of the screen", "Shade visible", [], True, RiskLevel.LOW
        )
        candidate = adapter.propose(step, "image", TaskState.new("Open shade"))
        self.assertEqual(candidate.parameters["direction"], "down")

    def test_explicit_open_settings_step_uses_deterministic_open_action(self):
        eco_agent = _FakeEcoAgent()
        eco_agent.name = "eco_mai-ui"
        eco_agent._infer_next_action = lambda *args: (
            '<tool_call>{"name":"mobile_use","arguments":'
            '{"action":"click","coordinate":[840,823]}}'
            '</tool_call>'
        )
        adapter = EcoExecutorAdapter(eco_agent)
        step = PlanStep(
            "s1",
            "Tap the Settings app icon on the home screen",
            "Settings opens",
            [],
            True,
            RiskLevel.LOW,
        )
        candidate = adapter.propose(step, "image", TaskState.new("Open Settings"))
        self.assertEqual(candidate.parameters, {"action": "open", "text": "Settings"})

    def test_low_confidence_cannot_complete_step(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._infer_transition_observation = lambda *args, **kwargs: {
            "before_ui_summary": "Home",
            "after_ui_summary": "App drawer",
            "action_result": "SUCCESS",
            "ui_changed": True,
            "step_progress": "STEP_COMPLETED",
            "task_progress": "TASK_UNKNOWN",
            "evidence": ["Unexpected app drawer is shown."],
            "confidence": 0.0,
            "uncertainty_reason": "Expected completion is not met.",
        }
        observer = EcoObserverAdapter(eco_agent)
        step = PlanStep("s1", "Open quick settings", "Panel visible", [], True, RiskLevel.LOW)
        task = TaskState.new("Open Bluetooth settings")
        task.steps = [step]

        result = observer.observe("a1", "before", "after", step, task)

        self.assertEqual(result.step_progress.value, "IN_PROGRESS")

    def test_single_string_evidence_is_not_split_into_characters(self):
        eco_agent = _FakeEcoAgent()
        eco_agent._validate_observer_preconditions = lambda *args, **kwargs: {
            "met": False,
            "confidence": 0.8,
            "evidence": "The home screen is obscured by an overlay.",
        }
        observer = EcoObserverAdapter(eco_agent)

        met, confidence, evidence = observer.validate_preconditions(
            "image", ["Home screen visible"], "overlay"
        )

        self.assertFalse(met)
        self.assertEqual(confidence, 0.8)
        self.assertEqual(evidence, ["The home screen is obscured by an overlay."])

    def test_opening_settings_is_navigation_not_setting_mutation(self):
        step = PlanStep(
            step_id="s1",
            step="Tap the Settings app icon in the app drawer",
            expectation="Settings opens",
            preconditions=["Settings icon visible"],
            offline_allowed=True,
            risk_level=RiskLevel.LOW,
        )
        self.assertEqual(_semantic_action_type(step, "click"), "CLICK")

    def test_explicit_setting_change_is_classified_as_mutation(self):
        step = PlanStep(
            step_id="s1",
            step="Turn off the Wi-Fi setting",
            expectation="Wi-Fi is off",
            preconditions=["Wi-Fi switch visible"],
            offline_allowed=True,
            risk_level=RiskLevel.MEDIUM,
        )
        self.assertEqual(_semantic_action_type(step, "click"), "MODIFY_SETTING")

    def test_adaptive_observer_reuses_ecoagent_transport(self):
        eco_agent = _FakeEcoAgent()
        observer = EcoObserverAdapter(eco_agent)
        met, confidence, evidence = observer.validate_preconditions(
            "before-image", ["Launcher visible"], "Launcher"
        )
        self.assertTrue(met)
        self.assertEqual(confidence, 0.9)
        self.assertEqual(evidence, ["launcher"])

        step = PlanStep(
            step_id="s1",
            step="Open Settings",
            expectation="Settings is visible",
            preconditions=["Launcher visible"],
            offline_allowed=True,
            risk_level=RiskLevel.LOW,
        )
        task = TaskState.new("Open Settings")
        task.steps = [step]
        result = observer.observe("a1", "before-image", "after-image", step, task)
        self.assertEqual(result.after_ui_summary, "Settings")
        self.assertEqual(len(eco_agent.calls), 2)
        self.assertEqual(eco_agent.calls[0][0], "preconditions")
        self.assertEqual(eco_agent.calls[1][0], "transition")

    def test_visible_goal_completion_can_skip_redundant_pending_steps(self):
        eco_agent = _FakeEcoAgent()
        observer = EcoObserverAdapter(eco_agent)
        first = PlanStep(
            step_id="s1",
            step="Open the app drawer",
            expectation="App drawer visible",
            preconditions=["Launcher visible"],
            offline_allowed=True,
            risk_level=RiskLevel.LOW,
        )
        second = PlanStep(
            step_id="s2",
            step="Tap Settings",
            expectation="Settings visible",
            preconditions=["Settings icon visible"],
            offline_allowed=True,
            risk_level=RiskLevel.LOW,
        )
        task = TaskState.new("Open Settings")
        task.steps = [first, second]

        result = observer.observe("a1", "before-image", "after-image", first, task)

        self.assertEqual(result.step_progress.value, "STEP_COMPLETED")
        self.assertEqual(result.task_progress, TaskProgress.TASK_COMPLETED)
        self.assertEqual(eco_agent.calls[-1][-2], "Open Settings")
        self.assertEqual(eco_agent.calls[-1][-1], ["Tap Settings"])


if __name__ == "__main__":
    unittest.main()
