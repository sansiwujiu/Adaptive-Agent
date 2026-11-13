import tempfile
import unittest
from pathlib import Path

from adaptive.whitelist import TaskWhitelist


class TaskWhitelistTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "whitelist.yaml"
        self.path.write_text(
            """
version: 1
tasks:
  - task_type: OPEN_SPECIFIC_APP
    required_parameters: [app_name]
    goal_patterns: ['(?:open|launch)\\s+.+']
    allowed_actions: [OPEN_APP, TAP]
    max_risk_level: LOW
""".strip(),
            encoding="utf-8",
        )
        self.whitelist = TaskWhitelist(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_matches_complete_goal_and_parameters(self):
        decision = self.whitelist.evaluate(
            "OPEN_SPECIFIC_APP", "Open Settings", {"app_name": "Settings"}
        )
        self.assertTrue(decision.allowed)

    def test_rejects_missing_parameter(self):
        decision = self.whitelist.evaluate("OPEN_SPECIFIC_APP", "Open Settings", {})
        self.assertFalse(decision.allowed)
        self.assertIn("MISSING_REQUIRED_PARAMETERS", decision.reason)

    def test_rejects_goal_with_extra_operation(self):
        decision = self.whitelist.evaluate(
            "OPEN_SPECIFIC_APP", "Open Settings and delete a file", {"app_name": "Settings"}
        )
        self.assertFalse(decision.allowed)


class ShippedWhitelistTest(unittest.TestCase):
    def setUp(self):
        self.whitelist = TaskWhitelist("config/task_whitelist.yaml")

    def test_allows_reviewed_in_app_search(self):
        decision = self.whitelist.evaluate(
            "SEARCH_WITHIN_APP",
            "Open Settings and search for Bluetooth",
            {"app_name": "Settings", "query": "Bluetooth"},
        )
        self.assertTrue(decision.allowed, decision.reason)

    def test_allows_read_only_query(self):
        decision = self.whitelist.evaluate(
            "READ_ONLY_QUERY",
            "How many attendees are in the next meeting",
            {"app_name": "Notes", "query": "next meeting attendees"},
        )
        self.assertTrue(decision.allowed, decision.reason)

    def test_does_not_whitelist_send_or_delete_tasks(self):
        for task_type in ("SEND_SMS", "DELETE_FILE", "ADD_CONTACT"):
            decision = self.whitelist.evaluate(task_type, "do it", {})
            self.assertFalse(decision.allowed)

    def test_android_world_allows_only_reviewed_local_fallback_tasks(self):
        for task_name in (
            "OpenAppTaskEval",
            "SystemWifiTurnOff",
            "SystemBluetoothTurnOn",
        ):
            decision = self.whitelist.evaluate(
                "ANDROID_WORLD_TASK", "benchmark goal", {"task_name": task_name}
            )
            self.assertTrue(decision.allowed, (task_name, decision.reason))

    def test_complex_android_world_task_is_not_locally_whitelisted(self):
        decision = self.whitelist.evaluate(
            "ANDROID_WORLD_TASK",
            "Turn off Wi-Fi and turn on Bluetooth",
            {"task_name": "TurnOffWifiAndTurnOnBluetooth"},
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "TASK_NAME_NOT_WHITELISTED")


if __name__ == "__main__":
    unittest.main()
