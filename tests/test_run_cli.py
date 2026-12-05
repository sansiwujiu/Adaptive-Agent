import unittest
from unittest.mock import patch

from adaptive.cli import _resolve_escalation_for_method
from run import build_parser, parse_task_parameters


class TaskParameterParsingTest(unittest.TestCase):
    def test_shell_friendly_key_value_parameter(self):
        self.assertEqual(
            parse_task_parameters("{}", ["app_name=Settings"]),
            {"app_name": "Settings"},
        )

    def test_repeated_parameters_and_json_scalars(self):
        self.assertEqual(
            parse_task_parameters("{}", ["attempts=3", "enabled=true"]),
            {"attempts": 3, "enabled": True},
        )

    def test_key_value_overrides_json(self):
        self.assertEqual(
            parse_task_parameters('{"app_name": "Clock"}', ["app_name=Settings"]),
            {"app_name": "Settings"},
        )

    def test_rejects_missing_equals_sign(self):
        with self.assertRaisesRegex(ValueError, "KEY=VALUE"):
            parse_task_parameters("{}", ["app_name"])

    def test_adaptive_method_defaults_to_full(self):
        self.assertEqual(build_parser().parse_args([]).method, "full")

    def test_runner_accepts_both_executor_names(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args([]).agent, "mai-ui")
        for name in ("ui-tars", "eco_ui-tars"):
            with self.subTest(name=name):
                self.assertEqual(parser.parse_args(["--agent", name]).agent, "ui-tars")

    def test_runner_selects_rpc_or_http(self):
        parser = build_parser()
        self.assertIsNone(parser.parse_args([]).transport)
        for transport in ("rpc", "http"):
            self.assertEqual(parser.parse_args(["--transport", transport]).transport, transport)

    def test_adaptive_method_accepts_controller_policies(self):
        for method in ("cloud_only", "edge_only", "naive_failover", "full"):
            with self.subTest(method=method):
                self.assertEqual(
                    build_parser().parse_args(["--method", method]).method,
                    method,
                )

    def test_edge_only_replans_locally_when_local_budget_is_exhausted(self):
        result = _resolve_escalation_for_method(
            "edge_only",
            {
                "decision": "REQUEST_CLOUD",
                "trigger": "LOCAL_BUDGET_EXHAUSTED",
            },
        )
        self.assertEqual(result["decision"], "LOCAL_REPLAN")
        self.assertEqual(result["trigger"], "LOCAL_BUDGET_EXHAUSTED")

    def test_edge_only_never_requests_cloud_for_other_escalations(self):
        result = _resolve_escalation_for_method(
            "edge_only",
            {"decision": "REQUEST_CLOUD", "trigger": "UI_UNRECOGNIZED"},
        )
        self.assertEqual(result["decision"], "SAFE_WAIT")

    def test_full_method_keeps_cloud_escalation(self):
        original = {
            "decision": "REQUEST_CLOUD",
            "trigger": "LOCAL_BUDGET_EXHAUSTED",
        }
        self.assertIs(_resolve_escalation_for_method("full", original), original)


if __name__ == "__main__":
    unittest.main()
