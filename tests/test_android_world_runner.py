import tempfile
import unittest
from unittest.mock import patch
from io import StringIO

from run_android_world import (
    _Tee,
    _android_env_windows_tempfile_compat,
    _required_setup_apps,
    build_parser,
)


class AndroidWorldRunnerParserTest(unittest.TestCase):
    def test_setup_selects_only_apps_declared_by_task(self):
        class CalendarApp:
            app_name = "simple calendar pro"

        class JoplinApp:
            app_name = "joplin"

        class Task:
            app_names = ("simple calendar pro",)

        setup_module = type(
            "Setup", (), {"_APPS": (JoplinApp, CalendarApp)}
        )
        self.assertEqual(
            _required_setup_apps(Task, setup_module),
            (CalendarApp,),
        )

    def test_tee_writes_to_console_and_log_streams(self):
        console = StringIO()
        log = StringIO()
        tee = _Tee(console, log)
        tee.write("event\n")
        tee.flush()
        self.assertEqual(console.getvalue(), "event\n")
        self.assertEqual(log.getvalue(), "event\n")

    def test_windows_temp_apk_is_visible_until_compat_context_exits(self):
        with patch("run_android_world.os.name", "nt"), patch(
            "run_android_world.sys.version_info", (3, 11)
        ):
            with _android_env_windows_tempfile_compat():
                with tempfile.NamedTemporaryFile(suffix=".apk") as handle:
                    path = handle.name
                    handle.write(b"apk")
                self.assertTrue(__import__("pathlib").Path(path).exists())
            self.assertFalse(__import__("pathlib").Path(path).exists())

    def test_adaptive_full_is_default(self):
        args = build_parser().parse_args([])
        self.assertEqual(args.runtime, "adaptive")
        self.assertEqual(args.method, "full")
        self.assertEqual(args.max_steps, 30)

    def test_controlled_method_and_fault_arguments(self):
        args = build_parser().parse_args(
            [
                "--method",
                "naive_failover",
                "--fault-at-action",
                "3",
                "--fault-duration-actions",
                "4",
                "--ui-perturb-at-action",
                "5",
                "--invalidate-plan-on-perturbation",
            ]
        )
        self.assertEqual(args.method, "naive_failover")
        self.assertEqual(args.fault_at_action, 3)
        self.assertEqual(args.fault_duration_actions, 4)
        self.assertEqual(args.ui_perturb_at_action, 5)
        self.assertTrue(args.invalidate_plan_on_perturbation)


if __name__ == "__main__":
    unittest.main()
