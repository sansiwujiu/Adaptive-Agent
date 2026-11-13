import unittest

from adaptive.fault_injection import FaultSchedule, UiPerturbationSchedule
from adaptive.models import GoalFact, TaskState
from run_android_world import _fault_status


class FaultScheduleTests(unittest.TestCase):
    def test_ui_perturbation_fires_once(self):
        schedule = UiPerturbationSchedule(
            at_action=3, kind="home", invalidate_cached_plan=True
        )
        self.assertFalse(schedule.active(2))
        self.assertTrue(schedule.active(3))
        self.assertFalse(schedule.active(4))
        self.assertTrue(schedule.invalidate_cached_plan)

    def test_invalid_ui_perturbation_is_rejected(self):
        with self.assertRaises(ValueError):
            UiPerturbationSchedule(at_action=1, kind="airplane")

    def test_action_window_is_inclusive_then_recovers(self):
        schedule = FaultSchedule(start_action=2, duration_actions=3)
        self.assertEqual(schedule.phase(1), "PRE_FAULT")
        self.assertTrue(schedule.active(2))
        self.assertTrue(schedule.active(4))
        self.assertFalse(schedule.active(5))
        self.assertEqual(schedule.phase(5), "RECOVERED")

    def test_disabled_schedule_stays_online(self):
        schedule = FaultSchedule()
        self.assertFalse(schedule.active(1))
        self.assertEqual(schedule.phase(1), "ONLINE")

    def test_invalid_values_are_rejected(self):
        with self.assertRaises(ValueError):
            FaultSchedule(start_action=0, duration_actions=1)
        with self.assertRaises(ValueError):
            FaultSchedule(start_action=1, duration_actions=-1)

    def test_semantic_fact_trigger_fires_after_confirmed_fact(self):
        task = TaskState.new("Turn off Wi-Fi and turn on Bluetooth")
        task.goal_facts["wifi"] = GoalFact(
            "wifi", "OFF", observed_value="OFF", status="ACHIEVED"
        )
        schedule = FaultSchedule(after_fact="wifi=OFF", duration_actions=2)
        self.assertTrue(schedule.active(4, task))
        self.assertEqual(schedule.trigger_reason, "AFTER_FACT:wifi=OFF")
        self.assertTrue(schedule.active(5, task))
        self.assertFalse(schedule.active(6, task))

    def test_unreached_semantic_trigger_is_reportable(self):
        task = TaskState.new("Turn off Wi-Fi")
        schedule = FaultSchedule(after_fact="wifi=OFF", duration_actions=2)
        self.assertFalse(schedule.active(5, task))
        self.assertFalse(schedule.triggered)
        self.assertEqual(_fault_status(schedule), "FAULT_NOT_TRIGGERED")

    def test_step_id_trigger_is_supported(self):
        task = TaskState.new("Open Settings")
        task.completed_steps = ["step-2"]
        schedule = FaultSchedule(after_step="step-2", duration_actions=1)
        self.assertTrue(schedule.active(3, task))
        self.assertEqual(schedule.trigger_reason, "AFTER_STEP:step-2")


if __name__ == "__main__":
    unittest.main()
